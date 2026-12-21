import os
import pytest
import requests
import tempfile
from unittest import mock
from helpers.config import (
    get_mqtt_info_from_supervisor,
    is_local_rtltcp_host,
    load_config,
    split_rtltcp_host,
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


def test_supervisor_lookup_failure_is_logged(monkeypatch, caplog):
    monkeypatch.setenv('SUPERVISOR_TOKEN', 'token')
    with mock.patch('helpers.config.requests.get',
                    side_effect=requests.ConnectionError('connection refused')):
        assert get_mqtt_info_from_supervisor({}) == {}
    assert 'Supervisor MQTT lookup failed: ConnectionError: connection refused' in caplog.text


def test_supervisor_lookup_http_error_is_logged(monkeypatch, caplog):
    monkeypatch.setenv('SUPERVISOR_TOKEN', 'token')
    resp = mock.Mock()
    resp.raise_for_status.side_effect = requests.HTTPError(
        '400 Client Error: Bad Request for url: http://supervisor/services/mqtt')
    with mock.patch('helpers.config.requests.get', return_value=resp):
        assert get_mqtt_info_from_supervisor({}) == {}
    assert 'Supervisor MQTT lookup failed: HTTPError: 400 Client Error' in caplog.text


class TestSupervisorBroker:
    def test_addon_mode_starts_without_broker(self, monkeypatch):
        """In add-on mode the broker is looked up later by the publisher, so
        loading the config must not depend on the Supervisor answering."""
        monkeypatch.setenv('SUPERVISOR_TOKEN', 'token')
        content = "meters:\n  - id: 1\n    protocol: scm\n    name: m\n    device_class: water\n"
        path = write_temp_yaml(content)
        try:
            with mock.patch('helpers.config.requests.get') as get:
                status, msg, config = load_config(path)
            get.assert_not_called()
        finally:
            os.unlink(path)
        assert status == 'success'
        assert config['mqtt']['use_supervisor'] is True
        assert config['mqtt']['host'] is None

    def test_configured_host_skips_supervisor(self, monkeypatch):
        monkeypatch.setenv('SUPERVISOR_TOKEN', 'token')
        path = write_temp_yaml(MINIMAL_YAML)
        try:
            status, msg, config = load_config(path)
        finally:
            os.unlink(path)
        assert status == 'success'
        assert config['mqtt']['use_supervisor'] is False
        assert config['mqtt']['host'] == '127.0.0.1'
