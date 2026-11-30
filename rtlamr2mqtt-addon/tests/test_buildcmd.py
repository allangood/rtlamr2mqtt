import pytest
from helpers.buildcmd import build_rtlamr_args, build_rtltcp_args


class TestBuildRtlamrArgs:
    def test_basic_args(self, sample_config):
        args = build_rtlamr_args(sample_config)
        assert '-format=json' in args
        assert '-server=127.0.0.1:1234' in args

    def test_default_unique(self, sample_config):
        """When no custom rtlamr params, -unique=true is added by default."""
        sample_config['custom_parameters']['rtlamr'] = ''
        args = build_rtlamr_args(sample_config)
        assert '-unique=true' in args

    def test_custom_unique_overrides_default(self, sample_config):
        """Custom -unique=false should replace the default -unique=true."""
        sample_config['custom_parameters']['rtlamr'] = '-unique=false'
        args = build_rtlamr_args(sample_config)
        assert '-unique=false' in args
        assert '-unique=true' not in args

    def test_filter_ids(self, sample_config):
        args = build_rtlamr_args(sample_config)
        filterid_args = [a for a in args if a.startswith('-filterid=')]
        assert len(filterid_args) == 1
        ids = filterid_args[0].split('=')[1].split(',')
        assert '33333333' in ids
        assert '22222222' in ids

    def test_msg_types(self, sample_config):
        args = build_rtlamr_args(sample_config)
        msgtype_args = [a for a in args if a.startswith('-msgtype=')]
        assert len(msgtype_args) == 1
        types = msgtype_args[0].split('=')[1].split(',')
        assert 'scm+' in types
        assert 'r900' in types

    def test_custom_parameters_merged(self, sample_config):
        sample_config['custom_parameters']['rtlamr'] = '-unique=false -duration=30m'
        args = build_rtlamr_args(sample_config)
        assert '-unique=false' in args
        assert '-duration=30m' in args

    def test_custom_server_param_removed(self, sample_config):
        sample_config['custom_parameters']['rtlamr'] = '-server=bad:5555 -unique=true'
        args = build_rtlamr_args(sample_config)
        server_args = [a for a in args if a.startswith('-server=')]
        assert len(server_args) == 1
        assert server_args[0] == '-server=127.0.0.1:1234'


class TestBuildRtlamrArgsListenMode:
    def test_no_filterid_when_no_meters(self, sample_config):
        sample_config['meters'] = {}
        args = build_rtlamr_args(sample_config)
        assert not any(a.startswith('-filterid=') for a in args)

    def test_msgtype_all_when_no_meters(self, sample_config):
        """Listen mode must use -msgtype=all so rtlamr decodes every protocol,
        not just the SCM default."""
        sample_config['meters'] = {}
        args = build_rtlamr_args(sample_config)
        msgtype_args = [a for a in args if a.startswith('-msgtype=')]
        assert msgtype_args == ['-msgtype=all']

    def test_format_and_server_still_present_in_listen_mode(self, sample_config):
        sample_config['meters'] = {}
        args = build_rtlamr_args(sample_config)
        assert '-format=json' in args
        assert '-server=127.0.0.1:1234' in args


class TestBuildRtltcpArgs:
    def test_local_basic(self, sample_config):
        args = build_rtltcp_args(sample_config)
        assert args is not None
        assert '-d' in args
        assert '0' in args

    def test_default_sample_rate(self, sample_config):
        """When no custom rtltcp params, -s 2048000 is added by default."""
        sample_config['custom_parameters']['rtltcp'] = ''
        args = build_rtltcp_args(sample_config)
        assert '-s' in args
        assert '2048000' in args

    def test_custom_sample_rate_overrides_default(self, sample_config):
        """Custom -s value should replace the default -s 2048000."""
        sample_config['custom_parameters']['rtltcp'] = '-s 1024000'
        args = build_rtltcp_args(sample_config)
        assert '-s' in args
        assert '1024000' in args
        assert '2048000' not in args

    def test_local_custom_device(self, sample_config):
        sample_config['general']['device_id'] = 2
        args = build_rtltcp_args(sample_config)
        assert '-d' in args
        assert '2' in args

    @pytest.mark.parametrize('serial', ['RTL912', '00000912', '0', '1'])
    def test_serial_takes_precedence_over_index(self, sample_config, serial):
        sample_config['general'].update(device_id=2, device_serial=serial)
        args = build_rtltcp_args(sample_config)
        assert args.count('-d') == 1
        assert args[args.index('-d') + 1] == f':{serial}'

    @pytest.mark.parametrize('custom', ['-d 1 -g 40', '-dRTL345 -g 40',
                                      '-d 1 -dRTL345 -g 40'])
    def test_custom_selector_cannot_override_usb_selection(self, sample_config, custom, caplog):
        sample_config['general']['device_serial'] = 'RTL912'
        sample_config['custom_parameters']['rtltcp'] = custom
        args = build_rtltcp_args(sample_config)
        assert args.count('-d') == 1
        assert args[args.index('-d') + 1] == ':RTL912'
        assert args[args.index('-g') + 1] == '40'
        assert 'RTL345' not in ' '.join(args)
        assert 'general.device_serial' in caplog.text

    def test_remote_with_serial_returns_none(self, sample_config):
        sample_config['general'].update(rtltcp_host='rtl-tcp.lan:1234', device_serial='RTL912')
        assert build_rtltcp_args(sample_config) is None

    def test_port_from_rtltcp_host(self, sample_config):
        """rtl_tcp must listen on the port rtlamr is told to connect to."""
        sample_config['general']['rtltcp_host'] = '127.0.0.1:1235'
        args = build_rtltcp_args(sample_config)
        assert args[args.index('-p') + 1] == '1235'

    def test_no_port_in_rtltcp_host_uses_rtltcp_default(self, sample_config):
        sample_config['general']['rtltcp_host'] = 'localhost'
        args = build_rtltcp_args(sample_config)
        assert '-p' not in args

    @pytest.mark.parametrize('custom', ['-p 5555 -g 40', '-p5555 -g 40'])
    def test_custom_port_parameter_dropped(self, sample_config, caplog, custom):
        """rtlamr connects to rtltcp_host, so rtl_tcp must listen on its port."""
        sample_config['general']['rtltcp_host'] = '127.0.0.1:1235'
        sample_config['custom_parameters']['rtltcp'] = custom
        args = build_rtltcp_args(sample_config)
        assert args.count('-p') == 1
        assert args[args.index('-p') + 1] == '1235'
        assert '5555' not in args and '-p5555' not in args
        assert args[args.index('-g') + 1] == '40'
        assert 'rtltcp_host' in caplog.text

    def test_remote_returns_none(self, sample_config):
        sample_config['general']['rtltcp_host'] = '192.168.1.100:1234'
        args = build_rtltcp_args(sample_config)
        assert args is None

    def test_custom_parameters_split(self, sample_config):
        """Custom parameters should be split into individual tokens."""
        sample_config['custom_parameters']['rtltcp'] = '-s 1024000 -g 40'
        args = build_rtltcp_args(sample_config)
        assert '-s' in args
        assert '1024000' in args
        assert '-g' in args
        assert '40' in args

    def test_args_are_separate_tokens(self, sample_config):
        """Each argument must be a separate token for create_subprocess_exec."""
        args = build_rtltcp_args(sample_config)
        # No element should contain a space
        for arg in args:
            assert ' ' not in arg, f"Argument '{arg}' contains a space — will break subprocess exec"
