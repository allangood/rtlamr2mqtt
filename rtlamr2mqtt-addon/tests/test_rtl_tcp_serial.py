"""Exercise the bundled C selector with synthetic librtlsdr USB descriptors."""

import os
from pathlib import Path
import shlex
import shutil
import subprocess

import pytest


@pytest.fixture(scope='module')
def serial_selector(tmp_path_factory):
    compiler = shlex.split(os.environ.get('CC', 'cc'))
    if not shutil.which(compiler[0]):
        pytest.skip('C compiler required to test the bundled rtl_tcp serial selector')
    directory = tmp_path_factory.mktemp('serial-selector')
    source = directory / 'selector.c'
    source.write_text(r'''
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
typedef struct { const char *serial; } rtlsdr_dev_t;
static char **serials;
static uint32_t count;
static uint32_t rtlsdr_get_device_count(void) { return count; }
static int rtlsdr_get_device_usb_strings(uint32_t i, char *v, char *p, char *s)
{
    (void)v; (void)p;
    if (strcmp(serials[i], "UNREADABLE") == 0) return -1;
    strcpy(s, serials[i]);
    return 0;
}
static int rtlsdr_get_usb_strings(rtlsdr_dev_t *d, char *v, char *p, char *s)
{
    (void)v; (void)p;
    if (strcmp(d->serial, "UNREADABLE") == 0) return -1;
    strcpy(s, d->serial);
    return 0;
}
#include "rtl_tcp_serial.h"
int main(int argc, char **argv)
{
    int index;
    rtlsdr_dev_t opened;
    if (argc < 2) return 2;
    if (strcmp(argv[1], "verify") == 0) {
        opened.serial = argv[3];
        return rtlamr_verify_serial(&opened, argv[2]) == 0 ? 0 : 1;
    }
    serials = argv + 2;
    count = (uint32_t)(argc - 2);
    index = rtlamr_device_by_serial(argv[1]);
    printf("%d\n", index);
    return index < 0 ? 1 : 0;
}
''')
    executable = directory / 'selector'
    header_directory = Path(__file__).resolve().parents[1]
    subprocess.run(compiler + ['-std=c99', '-Wall', '-Wextra', '-Werror',
                              '-I', str(header_directory), str(source), '-o', str(executable)],
                   check=True, capture_output=True, text=True)
    return executable


@pytest.mark.parametrize('devices, expected', [
    ([], -1),
    (['RTL912', 'RTL345'], 0),
    (['RTL345', 'RTL912'], 1),
    (['RTL345'], -1),
    (['RTL912-extra', 'prefix-RTL912'], -1),
    (['RTL912', 'RTL912'], -1),
    (['UNREADABLE', 'RTL912'], -1),
    (['RTL912', 'UNREADABLE'], -1),
])
def test_exact_unique_selection(serial_selector, devices, expected):
    result = subprocess.run([str(serial_selector), 'RTL912', *devices],
                            capture_output=True, text=True, check=False)
    assert int(result.stdout) == expected
    assert result.returncode == (0 if expected >= 0 else 1)


@pytest.mark.parametrize('serial', ['0', '1', '00000001'])
def test_numeric_serial_cannot_select_an_index(serial_selector, serial):
    result = subprocess.run([str(serial_selector), serial, 'RTL345', serial],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 0
    assert result.stdout.strip() == '1'


@pytest.mark.parametrize('serial', ['0', '1', '00000001'])
def test_missing_numeric_serial_does_not_use_an_index(serial_selector, serial):
    result = subprocess.run([str(serial_selector), serial, 'RTL345', 'RTL912'],
                            capture_output=True, text=True, check=False)
    assert result.returncode == 1
    assert result.stdout.strip() == '-1'


@pytest.mark.parametrize('opened, expected', [('RTL912', 0), ('RTL345', 1), ('UNREADABLE', 1)])
def test_opened_handle_must_match(serial_selector, opened, expected):
    result = subprocess.run([str(serial_selector), 'verify', 'RTL912', opened], check=False)
    assert result.returncode == expected
