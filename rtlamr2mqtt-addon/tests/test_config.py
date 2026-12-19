import os
import pytest
import tempfile
import asyncio
import threading
import time
import requests
from helpers import config as config_module
from helpers.config import (
    discover_mqtt_from_supervisor, is_local_rtltcp_host, load_config, split_rtltcp_host,
)


def write_temp_yaml(content):
    """Write YAML content to a temp file and return the path."""
    f = tempfile.NamedTemporaryFile(mode='w', suffix='.yaml', delete=False, encoding='utf-8')
    f.write(content)
    f.close()
    return f.name


MINIMAL_YAML = """
mqtt:
  host: 127.0.0.1
meters:
  - id: 12345678
    protocol: scm
    name: test_meter
    device_class: water
"""

FULL_YAML = """
general:
  sleep_for: 60
  watchdog_timeout: 1800
  verbosity: debug
  device_id: 1
  rtltcp_host: "192.168.1.100:1234"
mqtt:
  host: 10.0.0.1
  port: 8883
  user: mqttuser
  password: mqttpass
  tls_enabled: true
  tls_insecure: true
  tls_ca: /etc/ssl/ca.crt
  tls_cert: /etc/ssl/client.crt
  tls_keyfile: /etc/ssl/client.key
  base_topic: meters
  ha_status_topic: ha/status
  ha_autodiscovery_topic: ha
custom_parameters:
  rtltcp: "-s 1024000"
  rtlamr: "-unique=false"
meters:
  - id: 11111111
    protocol: r900
    name: gas_meter
    format: "#####.##"
    unit_of_measurement: ft3
    icon: mdi:fire
    device_class: gas
    state_class: total_increasing
"""


class TestLoadConfig:
    def test_minimal_config_defaults(self):
        path = write_temp_yaml(MINIMAL_YAML)
        try:
            status, msg, config = load_config(path)
            assert status == 'success'
            assert config['general']['sleep_for'] == 0
            assert config['general']['watchdog_timeout'] == 0
            assert config['general']['verbosity'] == 'info'
            assert config['general']['device_id'] == 0
            assert config['general']['rtltcp_host'] == '127.0.0.1:1234'
            assert config['mqtt']['port'] == 1883
            assert config['mqtt']['user'] is None
            assert config['mqtt']['tls_enabled'] is False
            assert config['mqtt']['base_topic'] == 'rtlamr'
            assert config['custom_parameters']['rtltcp'] == ''
            assert config['custom_parameters']['rtlamr'] == ''
        finally:
            os.unlink(path)

    def test_full_config(self):
        path = write_temp_yaml(FULL_YAML)
        try:
            status, msg, config = load_config(path)
            assert status == 'success'
            assert config['general']['sleep_for'] == 60
            assert config['general']['watchdog_timeout'] == 1800
            assert config['general']['verbosity'] == 'debug'
            assert config['general']['device_id'] == 1
            assert config['general']['rtltcp_host'] == '192.168.1.100:1234'
            assert config['mqtt']['host'] == '10.0.0.1'
            assert config['mqtt']['port'] == 8883
            assert config['mqtt']['tls_enabled'] is True
            assert config['mqtt']['base_topic'] == 'meters'
        finally:
            os.unlink(path)

    def test_meters_keyed_by_id(self):
        path = write_temp_yaml(MINIMAL_YAML)
        try:
            status, msg, config = load_config(path)
            assert '12345678' in config['meters']
            assert config['meters']['12345678']['name'] == 'test_meter'
            assert config['meters']['12345678']['state_class'] == 'total_increasing'
        finally:
            os.unlink(path)

    def test_missing_file(self):
        status, msg, config = load_config('/nonexistent/path.yaml')
        assert status == 'error'
        assert config is None

    def test_no_meters_section(self):
        path = write_temp_yaml("mqtt:\n  host: 127.0.0.1\n")
        try:
            status, msg, config = load_config(path)
            assert status == 'error'
        finally:
            os.unlink(path)

    def test_no_mqtt_host(self):
        content = "meters:\n  - id: 1\n    protocol: scm\n    name: m\n    device_class: water\n"
        path = write_temp_yaml(content)
        try:
            status, msg, config = load_config(path)
            # Without SUPERVISOR_TOKEN env var, this should fail
            assert status == 'error'
        finally:
            os.unlink(path)

    def test_negative_watchdog_timeout_fails(self):
        path = write_temp_yaml("general:\n  watchdog_timeout: -1\n" + MINIMAL_YAML)
        try:
            status, msg, config = load_config(path)
            assert status == 'error'
            assert 'watchdog_timeout' in msg
        finally:
            os.unlink(path)

    def test_empty_meters_list_without_listen_mode_fails(self):
        path = write_temp_yaml("mqtt:\n  host: 127.0.0.1\nmeters: []\n")
        try:
            status, msg, config = load_config(path)
            assert status == 'error'
        finally:
            os.unlink(path)

    def test_listen_mode_default_is_false(self):
        path = write_temp_yaml(MINIMAL_YAML)
        try:
            status, msg, config = load_config(path)
            assert status == 'success'
            assert config['general']['listen_mode'] is False
        finally:
            os.unlink(path)

    def test_listen_mode_no_meters_required(self):
        content = "general:\n  listen_mode: true\nmqtt:\n  host: 127.0.0.1\n"
        path = write_temp_yaml(content)
        try:
            status, msg, config = load_config(path)
            assert status == 'success'
            assert config['general']['listen_mode'] is True
        finally:
            os.unlink(path)

    def test_listen_mode_forces_sleep_for_zero(self):
        content = "general:\n  listen_mode: true\n  sleep_for: 60\nmqtt:\n  host: 127.0.0.1\n"
        path = write_temp_yaml(content)
        try:
            status, msg, config = load_config(path)
            assert status == 'success'
            assert config['general']['sleep_for'] == 0
        finally:
            os.unlink(path)

    def test_device_id_as_integer(self):
        content = """
general:
  device_id: 2
mqtt:
  host: 127.0.0.1
meters:
  - id: 12345678
    protocol: scm
    name: test_meter
    device_class: water
"""
        path = write_temp_yaml(content)
        try:
            status, msg, config = load_config(path)
            assert status == 'success'
            assert config['general']['device_id'] == 2
            assert isinstance(config['general']['device_id'], int)
        finally:
            os.unlink(path)


class TestRtltcpHost:
    @pytest.mark.parametrize('value, expected', [
        ('127.0.0.1:1235', ('127.0.0.1', '1235')),
        ('localhost', ('localhost', None)),
        ('192.168.1.100:1234', ('192.168.1.100', '1234')),
    ])
    def test_split(self, value, expected):
        assert split_rtltcp_host(value) == expected

    @pytest.mark.parametrize('value, local', [
        ('127.0.0.1:1234', True),
        ('localhost', True),
        ('192.168.1.100:1234', False),
        ('rtl-tcp.lan', False),
    ])
    def test_is_local(self, value, local):
        assert is_local_rtltcp_host(value) is local


NO_HOST_YAML = "meters:\n  - id: 1\n    protocol: scm\n    name: m\n    device_class: water\n"


class FakeResponse:
    def __init__(self, data, status_code=200):
        self._data = data
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f'HTTP {self.status_code}')

    def json(self):
        return {'result': 'ok', 'data': self._data}


BROKER = {'host': 'core-mosquitto', 'port': 1883, 'username': 'u', 'password': 'p', 'ssl': False}


class TestSupervisorMqttDiscovery:
    @pytest.fixture(autouse=True)
    def env(self, monkeypatch):
        monkeypatch.setenv('SUPERVISOR_TOKEN', 'token')

    def fake_responses(self, monkeypatch, *responses):
        responses = list(responses)
        self.calls = 0

        def fake_get(*args, **kwargs):
            self.calls += 1
            result = responses.pop(0) if len(responses) > 1 else responses[0]
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(config_module.requests, 'get', fake_get)

    def test_load_config_defers_lookup_when_token_present(self):
        path = write_temp_yaml(NO_HOST_YAML)
        try:
            status, msg, config = load_config(path)
        finally:
            os.unlink(path)
        assert status == 'success'
        assert config['mqtt']['discover_from_supervisor'] is True
        assert config['mqtt']['host'] is None

    def test_load_config_fails_without_token(self, monkeypatch):
        monkeypatch.setenv('SUPERVISOR_TOKEN', '')
        path = write_temp_yaml(NO_HOST_YAML)
        try:
            status, msg, config = load_config(path)
        finally:
            os.unlink(path)
        assert status == 'error'

    async def test_retries_until_supervisor_answers(self, monkeypatch):
        self.fake_responses(monkeypatch, requests.ConnectionError('unreachable'),
                            FakeResponse({}, status_code=400), FakeResponse(BROKER))
        mqtt = {}
        error = await discover_mqtt_from_supervisor(mqtt, asyncio.Event(), retry_delays=(0, 0, 0))
        assert error is None
        assert self.calls == 3
        assert (mqtt['host'], mqtt['port'], mqtt['user']) == ('core-mosquitto', 1883, 'u')

    async def test_reports_last_error_when_retries_run_out(self, monkeypatch):
        self.fake_responses(monkeypatch, FakeResponse({**BROKER, 'port': None}))
        error = await discover_mqtt_from_supervisor({}, asyncio.Event(), retry_delays=(0, 0))
        assert self.calls == 3
        assert 'invalid MQTT port' in error

    async def test_rejected_token_fails_without_retrying(self, monkeypatch):
        self.fake_responses(monkeypatch, FakeResponse({}, status_code=401))
        error = await discover_mqtt_from_supervisor({}, asyncio.Event(), retry_delays=(0, 0))
        assert self.calls == 1
        assert 'HTTP 401' in error

    async def test_deadline_stops_retrying(self, monkeypatch):
        self.fake_responses(monkeypatch, requests.ConnectionError('unreachable'))
        error = await asyncio.wait_for(discover_mqtt_from_supervisor(
            {}, asyncio.Event(), retry_delays=(0, 60, 60), deadline=0.5), timeout=2)
        assert self.calls == 3
        assert 'ConnectionError' in error

    async def test_shortens_last_backoff_to_try_before_deadline(self, monkeypatch):
        self.fake_responses(monkeypatch, requests.ConnectionError('unreachable'),
                            requests.ConnectionError('unreachable'), FakeResponse(BROKER))
        mqtt = {}
        error = await asyncio.wait_for(discover_mqtt_from_supervisor(
            mqtt, asyncio.Event(), retry_delays=(0, 60), deadline=0.5), timeout=2)
        assert error is None
        assert self.calls == 3
        assert mqtt['host'] == 'core-mosquitto'

    async def test_stop_interrupts_backoff(self, monkeypatch):
        self.fake_responses(monkeypatch, requests.ConnectionError('unreachable'))
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(0.05, stop.set)
        error = await asyncio.wait_for(
            discover_mqtt_from_supervisor({}, stop, retry_delays=(60,)), timeout=5)
        assert error is None
        assert self.calls == 1

    @pytest.mark.parametrize('port', [0, 65536])
    async def test_rejects_out_of_range_port(self, monkeypatch, port):
        self.fake_responses(monkeypatch, FakeResponse({**BROKER, 'port': port}))
        error = await discover_mqtt_from_supervisor({}, asyncio.Event(), retry_delays=())
        assert 'invalid MQTT port' in error

    @pytest.fixture
    def hanging_get(self, monkeypatch):
        release = threading.Event()

        def fake_get(*args, **kwargs):
            release.wait(10)
            raise requests.ConnectionError('released')

        monkeypatch.setattr(config_module.requests, 'get', fake_get)
        yield
        release.set()

    async def test_stop_abandons_in_flight_request(self, hanging_get):
        stop = asyncio.Event()
        asyncio.get_running_loop().call_later(0.05, stop.set)
        error = await asyncio.wait_for(
            discover_mqtt_from_supervisor({}, stop, retry_delays=()), timeout=2)
        assert error is None

    async def test_abandons_hung_attempt_and_retries(self, monkeypatch):
        release = threading.Event()
        calls = []

        def fake_get(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                release.wait(10)
                raise requests.ConnectionError('released')
            return FakeResponse(BROKER)

        monkeypatch.setattr(config_module.requests, 'get', fake_get)
        mqtt = {}
        try:
            error = await asyncio.wait_for(discover_mqtt_from_supervisor(
                mqtt, asyncio.Event(), retry_delays=(0,), deadline=5, attempt_timeout=0.1),
                timeout=2)
        finally:
            release.set()
        assert error is None
        assert len(calls) == 2
        assert mqtt['host'] == 'core-mosquitto'

    async def test_gives_slow_supervisor_longer_after_abandoning(self, monkeypatch):
        calls = []

        def slow_get(*args, **kwargs):
            calls.append(1)
            time.sleep(0.15)
            return FakeResponse(BROKER)

        monkeypatch.setattr(config_module.requests, 'get', slow_get)
        mqtt = {}
        error = await asyncio.wait_for(discover_mqtt_from_supervisor(
            mqtt, asyncio.Event(), retry_delays=(0, 0, 0), deadline=5, attempt_timeout=0.1),
            timeout=3)
        assert error is None
        assert len(calls) == 2
        assert mqtt['host'] == 'core-mosquitto'

    async def test_deadline_bounds_in_flight_request(self, hanging_get):
        error = await asyncio.wait_for(
            discover_mqtt_from_supervisor({}, asyncio.Event(), retry_delays=(), deadline=0.1),
            timeout=2)
        assert 'deadline' in error

    def test_listen_mode_needs_no_broker(self, monkeypatch):
        monkeypatch.setenv('SUPERVISOR_TOKEN', '')
        path = write_temp_yaml("general:\n  listen_mode: true\n")
        try:
            status, msg, config = load_config(path)
        finally:
            os.unlink(path)
        assert status == 'success'
        assert config['mqtt']['discover_from_supervisor'] is False

    def test_listen_mode_skips_supervisor_lookup(self):
        path = write_temp_yaml("general:\n  listen_mode: true\n")
        try:
            status, msg, config = load_config(path)
        finally:
            os.unlink(path)
        assert status == 'success'
        assert config['mqtt']['discover_from_supervisor'] is False

    @pytest.mark.parametrize('port', [True, 1883.9, '1883.0', -1])
    async def test_rejects_non_integer_port(self, monkeypatch, port):
        self.fake_responses(monkeypatch, FakeResponse({**BROKER, 'port': port}))
        error = await discover_mqtt_from_supervisor({}, asyncio.Event(), retry_delays=())
        assert 'invalid MQTT port' in error

    async def test_accepts_numeric_string_port(self, monkeypatch):
        self.fake_responses(monkeypatch, FakeResponse({**BROKER, 'port': '1884'}))
        mqtt = {}
        assert await discover_mqtt_from_supervisor(mqtt, asyncio.Event(), retry_delays=()) is None
        assert mqtt['port'] == 1884

    async def test_abnormal_thread_exit_is_reported(self, monkeypatch):
        def fake_get(*args, **kwargs):
            raise SystemExit('worker died')

        monkeypatch.setattr(config_module.requests, 'get', fake_get)
        error = await asyncio.wait_for(
            discover_mqtt_from_supervisor({}, asyncio.Event(), retry_delays=()), timeout=2)
        assert 'exited abnormally' in error
