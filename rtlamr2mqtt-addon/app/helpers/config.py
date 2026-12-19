"""
Helper functions for loading configuration files
"""

import asyncio
import logging
import os
import threading
import requests
from json import load
from yaml import safe_load

logger = logging.getLogger('rtlamr2mqtt')

# rtltcp_host values that mean "run rtl_tcp locally and manage its dongle"
LOCAL_RTLTCP_HOSTS = ('127.0.0.1', 'localhost')


def split_rtltcp_host(rtltcp_host):
    """
    Split rtltcp_host ('host' or 'host:port') into (host, port).
    port is None when not given; rtl_tcp then uses its default, 1234.
    """
    host, _, port = rtltcp_host.partition(':')
    return host, port or None


def is_local_rtltcp_host(rtltcp_host):
    return split_rtltcp_host(rtltcp_host)[0] in LOCAL_RTLTCP_HOSTS


SUPERVISOR_MQTT_URL = 'http://supervisor/services/mqtt'
# Backoff between Supervisor MQTT lookups, capped by SUPERVISOR_DISCOVERY_DEADLINE
SUPERVISOR_RETRY_DELAYS = (2, 4, 8, 16, 30, 30, 30, 30)
SUPERVISOR_DISCOVERY_DEADLINE = 150
# Time kept free before the deadline so the last backoff still leads to a lookup
SUPERVISOR_FINAL_ATTEMPT_RESERVE = 5
# Wall-clock limit for the first lookup, doubled after each abandoned one;
# requests' timeouts don't bound a request's total time
SUPERVISOR_ATTEMPT_TIMEOUT = 15


class SupervisorAuthError(Exception):
    """The Supervisor rejected our token; retrying won't help."""


def fetch_supervisor_mqtt(token, read_timeout=10):
    """
    One lookup of the MQTT service from the Supervisor API.
    Returns the broker settings or raises.
    """
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    resp = requests.get(SUPERVISOR_MQTT_URL, headers=headers, timeout=(5, read_timeout))
    if resp.status_code in (401, 403):
        raise SupervisorAuthError(f'Supervisor rejected the token (HTTP {resp.status_code})')
    resp.raise_for_status()
    data = resp.json().get('data') or {}
    host = data.get('host')
    if not host or not isinstance(host, str):
        raise ValueError('Supervisor returned no MQTT host')
    port = data.get('port')
    if isinstance(port, str) and port.strip().isdigit():
        port = int(port)
    # bool is an int subclass, and int() would silently truncate floats
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError(f"Supervisor returned an invalid MQTT port: {data.get('port')!r}")
    return {
        'host': host,
        'port': port,
        'user': data.get('username', None),
        'password': data.get('password', None),
        'tls_enabled': bool(data.get('ssl', False)),
    }


async def _run_in_daemon_thread(func, *args):
    """
    Like asyncio.to_thread, but on a daemon thread outside the default
    executor. asyncio.run() joins the default executor on exit, so an
    abandoned blocking request there would hold up shutdown.
    """
    loop = asyncio.get_running_loop()
    future = loop.create_future()

    def resolve(result, error):
        if future.done():
            return
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(result)

    def target():
        try:
            outcome = (func(*args), None)
        except Exception as err:
            outcome = (None, err)
        except BaseException as err:
            outcome = (None, RuntimeError(f'lookup thread exited abnormally: {err!r}'))
        try:
            loop.call_soon_threadsafe(resolve, *outcome)
        except RuntimeError:
            pass  # the loop already closed

    threading.Thread(target=target, daemon=True).start()
    return await future


async def _wait_unless_stopped(awaitable, stop_event, timeout):
    """
    Await `awaitable` for at most `timeout` seconds, giving up early if
    stop_event is set. Returns (finished, stopped, result); `result` re-raises
    any exception from the awaitable.
    """
    task = asyncio.ensure_future(awaitable)
    stopper = asyncio.ensure_future(stop_event.wait())
    try:
        await asyncio.wait({task, stopper}, timeout=max(timeout, 0),
                           return_when=asyncio.FIRST_COMPLETED)
    finally:
        stopper.cancel()
        if not task.done():
            task.cancel()
    if task.done() and not task.cancelled():
        task.exception()  # mark retrieved so a discarded failure isn't logged as unhandled
    if stop_event.is_set():
        return False, True, None
    if not task.done() or task.cancelled():
        return False, False, None
    return True, False, task.result()


async def discover_mqtt_from_supervisor(mqtt_config, stop_event,
                                        retry_delays=SUPERVISOR_RETRY_DELAYS,
                                        deadline=SUPERVISOR_DISCOVERY_DEADLINE,
                                        attempt_timeout=SUPERVISOR_ATTEMPT_TIMEOUT):
    """
    Fill mqtt_config from the Supervisor, retrying transient failures (for
    example the MQTT service not being registered yet) with backoff. The
    whole lookup, including in-flight requests, is limited to `deadline`
    seconds, an attempt is abandoned after `attempt_timeout` seconds (doubled
    after each abandoned attempt, so a slow but working Supervisor still gets
    through), and
    setting stop_event abandons it immediately.
    Returns None on success or stop, otherwise a description of the last error.
    """
    token = os.getenv("SUPERVISOR_TOKEN")
    loop = asyncio.get_running_loop()
    give_up_at = loop.time() + deadline
    error = 'no attempt made before the deadline'
    attempt_limit = attempt_timeout
    for attempt, delay in enumerate((*retry_delays, None), start=1):
        remaining = give_up_at - loop.time()
        if remaining <= 0:
            break
        wait = min(attempt_limit, remaining)
        try:
            finished, stopped, result = await _wait_unless_stopped(
                _run_in_daemon_thread(fetch_supervisor_mqtt, token, min(10, wait)),
                stop_event, wait)
        except SupervisorAuthError as err:
            return str(err)
        except Exception as err:
            error = f'{type(err).__name__}: {err}'
        else:
            if stopped:
                return None
            if finished:
                mqtt_config.update(result)
                return None
            if wait < remaining:
                error = f'request still running after {wait:.0f}s'
                attempt_limit *= 2
            else:
                error = f'request still running at the {deadline}s deadline'
        if delay is None:
            break
        remaining = give_up_at - loop.time()
        reserve = min(SUPERVISOR_FINAL_ATTEMPT_RESERVE, deadline / 10)
        if remaining <= reserve:
            break
        delay = min(delay, remaining - reserve)
        logger.warning('Supervisor MQTT lookup failed (attempt %d): %s; retrying in %.0fs',
                       attempt, error, delay)
        _, stopped, _ = await _wait_unless_stopped(asyncio.sleep(delay), stop_event, delay + 1)
        if stopped:
            return None
    return error


def load_config(config_path=None):
    """
    Load the configuration file.
    Returns a tuple of (status, message, config_dict).
    """
    # Search for config file in default locations if no path given
    search_paths = [
        '/data/options.json',
        '/data/options.js',
        '/data/options.yaml',
        '/data/options.yml',
        '/etc/rtlamr2mqtt.yaml',
    ]
    if config_path is None:
        for path in search_paths:
            if os.path.isfile(path) and os.access(path, os.R_OK):
                config_path = path
                break
    if config_path is None:
        return ('error', 'No config file found.', None)

    if not os.path.isfile(config_path):
        return ('error', 'Config file not found.', None)
    if not os.access(config_path, os.R_OK):
        return ('error', 'Config file not readable.', None)

    file_extension = os.path.splitext(config_path)[1]
    if file_extension in ['.json', '.js']:
        with open(config_path, 'r', encoding='utf-8') as file:
            config = load(file)
    elif file_extension in ['.yaml', '.yml']:
        with open(config_path, 'r', encoding='utf-8') as file:
            config = safe_load(file)
    else:
        return ('error', 'Config file format not supported.', None)

    # Parse sections with defaults
    general = config.get('general') or {}
    mqtt = config.get('mqtt') or {}
    custom_parameters = config.get('custom_parameters') or {}

    # General section
    general['listen_mode'] = bool(general.get('listen_mode', False))
    general['sleep_for'] = int(general.get('sleep_for', 0))
    general['watchdog_timeout'] = int(general.get('watchdog_timeout', 0))
    general['verbosity'] = str(general.get('verbosity', 'info'))
    general['device_id'] = int(general.get('device_id', 0))
    general['rtltcp_host'] = str(general.get('rtltcp_host', '127.0.0.1:1234'))

    if general['watchdog_timeout'] < 0:
        return ('error', 'watchdog_timeout must be 0 (disabled) or a positive number of seconds.',
                None)

    if not (config.get('meters') or []) and not general['listen_mode']:
        return ('error', 'No meters configured. Add at least one meter or enable listen_mode to discover meter IDs.', None)

    if general['listen_mode']:
        general['sleep_for'] = 0

    # MQTT section
    mqtt['host'] = mqtt.get('host', None)
    # Without a host, main() looks the broker up from the Supervisor once
    # signal handling and logging are in place, since that can take minutes.
    # Listen mode never publishes, so it needs no broker.
    mqtt['discover_from_supervisor'] = (mqtt['host'] is None and not general['listen_mode']
                                        and bool(os.getenv('SUPERVISOR_TOKEN')))
    if mqtt['host'] is None:
        for key in ('port', 'user', 'password'):
            mqtt.setdefault(key, None)
        mqtt.setdefault('tls_enabled', False)
    else:
        mqtt['port'] = int(mqtt.get('port', 1883))
        mqtt['user'] = mqtt.get('user', None)
        mqtt['password'] = mqtt.get('password', None)
        mqtt['tls_enabled'] = bool(mqtt.get('tls_enabled', False))
    if mqtt['host'] is None and not mqtt['discover_from_supervisor'] and not general['listen_mode']:
        return ('error', 'No MQTT broker information found. Set mqtt.host, or run as a '
                'Home Assistant add-on to discover it from the Supervisor.', None)
    mqtt['tls_insecure'] = bool(mqtt.get('tls_insecure', False))
    mqtt['tls_ca'] = mqtt.get('tls_ca', None)
    mqtt['tls_cert'] = mqtt.get('tls_cert', None)
    mqtt['tls_keyfile'] = mqtt.get('tls_keyfile', None)
    mqtt['base_topic'] = str(mqtt.get('base_topic', 'rtlamr'))
    mqtt['ha_status_topic'] = str(mqtt.get('ha_status_topic', 'homeassistant/status'))
    mqtt['ha_autodiscovery_topic'] = mqtt.get('ha_autodiscovery_topic', 'homeassistant')
    mqtt['discovery_interval'] = int(mqtt.get('discovery_interval', 300))

    # Custom parameters section (defaults like -s 2048000 and -unique=true
    # are applied in buildcmd.py only when not overridden here)
    custom_parameters['rtltcp'] = str(custom_parameters.get('rtltcp', ''))
    custom_parameters['rtlamr'] = str(custom_parameters.get('rtlamr', ''))

    # Convert meters list to dict keyed by ID
    meters = {}
    meters_allowed_keys = [
        'id', 'protocol', 'name', 'format', 'unit_of_measurement',
        'icon', 'device_class', 'state_class', 'expire_after',
        'force_update', 'manufacturer', 'model',
    ]
    for m in config.get('meters') or []:
        m['state_class'] = m.get('state_class', 'total_increasing')
        meters[str(m['id'])] = {key: value for key, value in m.items() if key in meters_allowed_keys}

    return ('success', 'Config loaded successfully', {
        'general': general,
        'mqtt': mqtt,
        'custom_parameters': custom_parameters,
        'meters': meters,
    })
