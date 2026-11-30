import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

import rtlamr2mqtt


class FakeTask:
    """Stands in for MeterReader / MQTTPublisher: run() executes the given behaviour."""

    def __init__(self, behaviour, **kwargs):
        self.kwargs = kwargs
        self.behaviour = behaviour

    async def run(self):
        await self.behaviour(self)


@pytest.fixture
def run_main(sample_config):
    # Remote rtl_tcp skips USB discovery and the local rtl_tcp process
    sample_config['general']['rtltcp_host'] = '10.0.0.5:1234'
    signal_handlers = []

    async def _run(reader_behaviour, publisher_behaviour=None):
        loop = asyncio.get_running_loop()

        async def idle(task):
            await task.kwargs['shutdown_event'].wait()

        proc = MagicMock()
        proc.start_with_retry = AsyncMock(return_value=True)
        proc.stop = AsyncMock()

        def make_process(**kwargs):
            _run.process_kwargs.append(kwargs)
            return proc

        with patch.object(rtlamr2mqtt, 'load_and_validate_config', return_value=sample_config), \
             patch.object(rtlamr2mqtt, 'which', return_value='/usr/bin/rtlamr'), \
             patch.object(rtlamr2mqtt, 'ManagedProcess', side_effect=make_process), \
             patch.object(rtlamr2mqtt.usbutil, 'tickle_rtl_tcp', AsyncMock()), \
             patch.object(rtlamr2mqtt, 'MeterReader',
                          side_effect=lambda **kw: FakeTask(reader_behaviour, **kw)), \
             patch.object(rtlamr2mqtt, 'MQTTPublisher',
                          side_effect=lambda **kw: FakeTask(publisher_behaviour or idle, **kw)), \
             patch.object(loop, 'add_signal_handler',
                          side_effect=lambda sig, cb: signal_handlers.append(cb)):
            await rtlamr2mqtt.main()

    # Behaviours can simulate SIGTERM by calling run_main.signal_handlers[0]()
    _run.signal_handlers = signal_handlers
    _run.process_kwargs = []
    return _run


class TestMainSerialSelection:
    @pytest.mark.parametrize('reverse', [False, True])
    async def test_startup_and_retry_select_same_serial(self, run_main, sample_config,
                                                      monkeypatch, reverse):
        monkeypatch.delenv('RTLAMR2MQTT_USE_MOCK', raising=False)
        sample_config['general'].update(rtltcp_host='127.0.0.1:1234', device_serial='RTL912')
        wanted = MagicMock(idVendor=0x0bda, idProduct=0x2838, serial_number='RTL912')
        other = MagicMock(idVendor=0x0bda, idProduct=0x2838, serial_number='RTL345')
        devices = [other, wanted] if reverse else [wanted, other]

        async def stop(task):
            run_main.signal_handlers[0]()

        with patch('helpers.usb_utils.usb.core.find', return_value=devices) as find:
            await run_main(stop)
            tcp = run_main.process_kwargs[0]
            assert tcp['command'][-2:] == ['-d', ':RTL912']
            # rtl_tcp retries must use the current USB order, not a cached index.
            find.return_value = list(reversed(devices))
            await tcp['on_retry']()
        wanted.reset.assert_called_once()
        other.reset.assert_not_called()

    async def test_missing_serial_aborts_before_process_creation(self, run_main,
                                                               sample_config, monkeypatch):
        monkeypatch.delenv('RTLAMR2MQTT_USE_MOCK', raising=False)
        sample_config['general'].update(rtltcp_host='127.0.0.1:1234', device_serial='RTL912')

        async def unused(task):
            pytest.fail('Reader must not start without the selected device')

        with patch.object(rtlamr2mqtt.usbutil, 'get_device_by_serial', return_value=None):
            with pytest.raises(SystemExit) as exc:
                await run_main(unused)
        assert exc.value.code == 1
        assert not run_main.process_kwargs

    @pytest.mark.parametrize('mode', ['remote', 'mock'])
    async def test_remote_and_mock_skip_local_usb(self, run_main, sample_config, monkeypatch, mode):
        sample_config['general']['device_serial'] = 'RTL912'
        if mode == 'mock':
            sample_config['general']['rtltcp_host'] = 'localhost:1234'
            monkeypatch.setenv('RTLAMR2MQTT_USE_MOCK', '1')

        async def stop(task):
            run_main.signal_handlers[0]()

        with patch('helpers.usb_utils.usb.core.find') as find:
            await run_main(stop)
            callback = run_main.process_kwargs[0]['on_retry']
            if callback:
                await callback()
            find.assert_not_called()


class TestMainExitCode:
    async def test_requested_shutdown_exits_cleanly(self, run_main):
        async def receive_sigterm(task):
            run_main.signal_handlers[0]()

        await run_main(receive_sigterm)  # no SystemExit raised

    async def test_reader_giving_up_exits_non_zero(self, run_main):
        """e.g. rtlamr could not be restarted: the reader sets shutdown and returns."""
        async def give_up(task):
            task.kwargs['shutdown_event'].set()

        with pytest.raises(SystemExit) as exc:
            await run_main(give_up)
        assert exc.value.code == 1

    async def test_publisher_crash_exits_non_zero(self, run_main):
        async def idle(task):
            await task.kwargs['shutdown_event'].wait()

        async def crash(task):
            raise RuntimeError('boom')

        with pytest.raises(SystemExit) as exc:
            await run_main(idle, crash)
        assert exc.value.code == 1
