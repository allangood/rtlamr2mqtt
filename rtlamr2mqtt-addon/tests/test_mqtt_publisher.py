import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from mqtt_publisher import MQTTPublisher


@pytest.fixture
def publisher(sample_config):
    queue = asyncio.Queue()
    shutdown = asyncio.Event()
    return MQTTPublisher(
        config=sample_config,
        reading_queue=queue,
        shutdown_event=shutdown,
    )


class TestMQTTPublisherInit:
    def test_creates_instance(self, publisher):
        assert publisher is not None
        assert publisher.base_topic == 'rtlamr'

    def test_builds_tls_context_when_enabled(self, sample_config):
        sample_config['mqtt']['tls_enabled'] = True
        sample_config['mqtt']['tls_ca'] = '/etc/ssl/ca.crt'
        queue = asyncio.Queue()
        shutdown = asyncio.Event()
        with patch('ssl.create_default_context') as mock_ssl:
            mock_ctx = MagicMock()
            mock_ssl.return_value = mock_ctx
            pub = MQTTPublisher(config=sample_config, reading_queue=queue, shutdown_event=shutdown)
        assert pub.tls_context is not None

    def test_no_tls_context_when_disabled(self, publisher):
        assert publisher.tls_context is None


class TestMQTTPublisherDiscovery:
    async def test_publish_discovery_all_meters(self, publisher):
        mock_client = AsyncMock()
        await publisher.publish_discovery(mock_client)
        # Should publish one discovery message per meter
        assert mock_client.publish.call_count == len(publisher.meters)

    async def test_discovery_payload_structure(self, publisher):
        mock_client = AsyncMock()
        await publisher.publish_discovery(mock_client)
        call_args = mock_client.publish.call_args_list[0]
        topic = call_args.kwargs.get('topic') or call_args[0][0]
        assert 'homeassistant/device/' in topic
        assert '/config' in topic


class TestMQTTPublisherReadings:
    async def test_publish_reading(self, publisher):
        mock_client = AsyncMock()
        reading = {
            'meter_id': '33333333',
            'consumption': 1978226,
            'message': {'Type': 7, 'TamperPhy': 3},
        }
        await publisher.publish_reading(mock_client, reading)
        # Should publish status, state, and attributes = 3 calls
        assert mock_client.publish.call_count == 3

    async def test_publish_reading_formats_number(self, publisher):
        mock_client = AsyncMock()
        reading = {
            'meter_id': '33333333',
            'consumption': 1978226,
            'message': {'Type': 7},
        }
        await publisher.publish_reading(mock_client, reading)
        # Find the state publish call
        for call in mock_client.publish.call_args_list:
            topic = call.kwargs.get('topic') or call[0][0]
            if '/state' in topic and 'status' not in topic:
                import json
                payload = json.loads(call.kwargs.get('payload') or call[0][1])
                assert payload['reading'] == '001978.226'
                break


class _FakeClient:
    """Async context manager that behaves like aiomqtt.Client but doesn't
    connect to a real broker. Properly propagates exceptions (unlike
    AsyncMock, whose __aexit__ returns a truthy mock and swallows them)."""

    async def __aenter__(self):
        return AsyncMock()  # stands in for the connected client

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return False  # never suppress exceptions


class TestMQTTPublisherReconnect:
    async def test_run_survives_mqtt_exception_group(self, sample_config):
        """Publisher.run() must not crash when _run_connected raises
        ExceptionGroup wrapping MqttError.

        Reproduces the production crash from 2026-04-14:
            ERROR: Task error: unhandled errors in a TaskGroup (1 sub-exception)
            INFO: Goodbye!

        Without the fix, the ExceptionGroup propagates out of run() because
        `except aiomqtt.MqttError` doesn't match ExceptionGroup. With the
        fix, it's caught and run() reconnects.
        """
        import aiomqtt

        queue = asyncio.Queue()
        shutdown = asyncio.Event()
        pub = MQTTPublisher(
            config=sample_config,
            reading_queue=queue,
            shutdown_event=shutdown,
        )

        call_count = 0
        original_run_connected = pub._run_connected

        async def fake_run_connected(client):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                # Simulate the ExceptionGroup that TaskGroup produces
                # when both subtasks hit MqttError on broker disconnect
                raise ExceptionGroup(
                    "unhandled errors in a TaskGroup",
                    [aiomqtt.MqttError("Connection lost")],
                )
            # Second call: shut down cleanly so run() exits
            shutdown.set()

        pub._run_connected = fake_run_connected

        with patch('mqtt_publisher.aiomqtt.Client', return_value=_FakeClient()):
            with patch('mqtt_publisher.aiomqtt.Will'):
                try:
                    await asyncio.wait_for(pub.run(), timeout=10.0)
                except (ExceptionGroup, Exception) as e:
                    pytest.fail(
                        f"run() crashed with {type(e).__name__}: {e}\n"
                        "The MqttError ExceptionGroup was not caught by the "
                        "reconnection loop."
                    )

        assert call_count == 2, (
            f"Expected 2 connection attempts (crash + reconnect), got {call_count}"
        )


class TestMQTTPublisherStatus:
    async def test_publish_online(self, publisher):
        mock_client = AsyncMock()
        await publisher.publish_status(mock_client, 'online')
        mock_client.publish.assert_called_once()
        call_args = mock_client.publish.call_args
        topic = call_args.kwargs.get('topic') or call_args[0][0]
        assert topic == 'rtlamr/status'
        payload = call_args.kwargs.get('payload') or call_args[0][1]
        assert payload == 'online'


@pytest.fixture
def supervisor_config(sample_config):
    mqtt = sample_config['mqtt']
    mqtt.update(use_supervisor=True, host=None, port=None, user=None, password=None,
                tls_enabled=False)
    return sample_config


SUPERVISOR_BROKER = {
    'host': 'core-mosquitto', 'port': 1883, 'user': 'addons', 'password': 'secret',
    'tls_enabled': False,
}


class TestMQTTPublisherSupervisorBroker:
    async def test_waits_for_broker_then_connects(self, supervisor_config, monkeypatch):
        """The Supervisor has no broker for the first two lookups (Mosquitto
        down or not registered yet); the publisher keeps waiting instead of
        failing, then connects with what the third lookup returns."""
        monkeypatch.setattr('mqtt_publisher.BROKER_LOOKUP_BACKOFF', [0.01])
        lookups = [{}, {}, dict(SUPERVISOR_BROKER)]
        shutdown = asyncio.Event()
        pub = MQTTPublisher(config=supervisor_config, reading_queue=asyncio.Queue(),
                            shutdown_event=shutdown)

        async def fake_run_connected(client):
            shutdown.set()
        pub._run_connected = fake_run_connected

        with patch('mqtt_publisher.cnf.get_mqtt_info_from_supervisor',
                   side_effect=lambda cfg: lookups.pop(0)) as lookup, \
                patch('mqtt_publisher.aiomqtt.Client', return_value=_FakeClient()) as client, \
                patch('mqtt_publisher.aiomqtt.Will'):
            await asyncio.wait_for(pub.run(), timeout=5.0)

        assert lookup.call_count == 3
        kwargs = client.call_args.kwargs
        assert kwargs['hostname'] == 'core-mosquitto'
        assert kwargs['port'] == 1883
        assert kwargs['username'] == 'addons'
        assert kwargs['password'] == 'secret'

    async def test_looks_up_broker_again_on_reconnect(self, supervisor_config, monkeypatch):
        import aiomqtt
        monkeypatch.setattr('mqtt_publisher.BROKER_LOOKUP_BACKOFF', [0.01])
        monkeypatch.setattr('mqtt_publisher.asyncio.sleep', AsyncMock())
        shutdown = asyncio.Event()
        pub = MQTTPublisher(config=supervisor_config, reading_queue=asyncio.Queue(),
                            shutdown_event=shutdown)
        calls = 0

        async def fake_run_connected(client):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise aiomqtt.MqttError('Connection lost')
            shutdown.set()
        pub._run_connected = fake_run_connected

        with patch('mqtt_publisher.cnf.get_mqtt_info_from_supervisor',
                   side_effect=lambda cfg: dict(SUPERVISOR_BROKER)) as lookup, \
                patch('mqtt_publisher.aiomqtt.Client', side_effect=lambda **kw: _FakeClient()), \
                patch('mqtt_publisher.aiomqtt.Will'):
            await asyncio.wait_for(pub.run(), timeout=5.0)

        assert lookup.call_count == 2

    async def test_shutdown_while_waiting_for_broker(self, supervisor_config, monkeypatch):
        monkeypatch.setattr('mqtt_publisher.BROKER_LOOKUP_BACKOFF', [30])
        shutdown = asyncio.Event()
        pub = MQTTPublisher(config=supervisor_config, reading_queue=asyncio.Queue(),
                            shutdown_event=shutdown)

        with patch('mqtt_publisher.cnf.get_mqtt_info_from_supervisor', return_value={}), \
                patch('mqtt_publisher.aiomqtt.Client') as client:
            task = asyncio.create_task(pub.run())
            await asyncio.sleep(0.1)
            shutdown.set()
            await asyncio.wait_for(task, timeout=2.0)

        client.assert_not_called()

    async def test_supervisor_tls_builds_context(self, supervisor_config):
        pub = MQTTPublisher(config=supervisor_config, reading_queue=asyncio.Queue(),
                            shutdown_event=asyncio.Event())
        assert pub.tls_context is None
        with patch('mqtt_publisher.cnf.get_mqtt_info_from_supervisor',
                   return_value=dict(SUPERVISOR_BROKER, tls_enabled=True, port=8883)):
            assert await pub._lookup_supervisor_broker() is True
        assert pub.tls_context is not None
        assert pub.port == 8883


class TestMQTTPublisherLastSeen:
    async def test_queued_reading_keeps_its_lastseen(self, publisher):
        import json
        mock_client = AsyncMock()
        reading = {
            'meter_id': '33333333',
            'consumption': 1978226,
            'message': {'Type': 7},
            'lastseen': '2026-12-21T03:00:00-05:00',
        }
        await publisher.publish_reading(mock_client, reading)
        for call in mock_client.publish.call_args_list:
            if call.kwargs['topic'].endswith('/state'):
                payload = json.loads(call.kwargs['payload'])
                assert payload['lastseen'] == '2026-12-21T03:00:00-05:00'
                break
        else:
            pytest.fail('no state message published')


class TestMQTTPublisherUnsentReading:
    async def test_reading_is_sent_after_reconnect(self, sample_config, monkeypatch):
        """The connection breaks while a reading is being published. The reading
        must be published once the broker is back, before the newer one."""
        import json
        import aiomqtt
        monkeypatch.setattr('mqtt_publisher.asyncio.sleep', AsyncMock())
        queue = asyncio.Queue()
        shutdown = asyncio.Event()
        pub = MQTTPublisher(config=sample_config, reading_queue=queue, shutdown_event=shutdown)
        for consumption in (1978226, 1978230):
            queue.put_nowait({
                'meter_id': '33333333',
                'consumption': consumption,
                'message': {'Type': 7},
            })
        published = []
        connections = 0

        async def fake_run_connected(client):
            nonlocal connections
            connections += 1

            async def publish(topic, payload, **_):
                if not topic.endswith('/state'):
                    return
                if connections == 1:
                    raise aiomqtt.MqttError('Operation timed out')
                published.append(json.loads(payload)['reading'])
                if queue.empty():
                    shutdown.set()
            client.publish = publish
            await pub._consume_readings(client)
        pub._run_connected = fake_run_connected

        with patch('mqtt_publisher.aiomqtt.Client', side_effect=lambda **kw: _FakeClient()), \
                patch('mqtt_publisher.aiomqtt.Will'):
            await asyncio.wait_for(pub.run(), timeout=5.0)

        assert published == ['001978.226', '001978.230']
