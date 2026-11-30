"""
Helper functions for USB handling
"""

import asyncio
import os
import re
import logging
from random import randrange
from struct import pack
import usb.core
import usb.util

from helpers.config import split_rtltcp_host

logger = logging.getLogger('rtlamr2mqtt')


def load_id_file(sdl_ids_file):
    """
    Load known RTL-SDR device vendor:product IDs from file.
    """
    device_ids = []
    with open(sdl_ids_file, 'r', encoding='utf-8') as f:
        for line in f:
            li = line.strip()
            if re.match(r"^(0[xX])?[A-Fa-f0-9]+:(0[xX])?[A-Fa-f0-9]+$", li):
                device_ids.append(li.lower())
    return device_ids


def find_rtl_sdr_devices():
    """
    Find all connected RTL-SDR devices.
    Returns a list of pyusb device objects.
    """
    sdl_file_path = os.path.join(os.path.dirname(__file__), 'sdl_ids.txt')
    known_ids = load_id_file(sdl_file_path)
    devices_found = []
    for dev in usb.core.find(find_all=True):
        for known_dev in known_ids:
            vid, pid = known_dev.split(':')
            if dev.idVendor == int(vid, 16) and dev.idProduct == int(pid, 16):
                devices_found.append(dev)
                break
    return devices_found


def get_device_by_index(index):
    """
    Get the RTL-SDR device at the given index.
    Returns the pyusb device object, or None if index is out of range.
    """
    devices = find_rtl_sdr_devices()
    if 0 <= index < len(devices):
        return devices[index]
    return None


def get_device_by_serial(serial):
    """Find one exact serial match; missing or duplicate serials fail closed."""
    matches = []
    unreadable = False
    for device in find_rtl_sdr_devices():
        try:
            if device.serial_number == serial:
                matches.append(device)
        except (usb.core.USBError, ValueError) as err:
            logger.warning('Could not read RTL-SDR serial: %s', err)
            unreadable = True
        finally:
            # Reading descriptors opens a handle. Release it before rtl_tcp starts.
            usb.util.dispose_resources(device)
    if unreadable:
        # An unreadable receiver might have the same serial. Do not guess.
        return None
    if len(matches) == 1:
        return matches[0]
    logger.warning('Expected one RTL-SDR with serial %r, found %d', serial, len(matches))
    return None


async def reset_usb_device(device_index, retries=4, retry_delay=0.5, *, device_serial=''):
    """
    Reset only the exact serial match when configured, otherwise the given index.
    The device can momentarily drop out of USB enumeration right after the
    previous rtl_tcp process is killed, so the lookup is retried briefly
    before giving up.
    Returns True if reset was successful, False otherwise.
    """
    device = None
    selector = f'serial {device_serial!r}' if device_serial else f'index {device_index}'
    for attempt in range(retries):
        device = (get_device_by_serial(device_serial) if device_serial
                  else get_device_by_index(device_index))
        if device is not None:
            break
        if attempt < retries - 1:
            await asyncio.sleep(retry_delay)

    if device is None:
        logger.warning('No unique RTL-SDR device found for %s', selector)
        return False
    try:
        device.reset()
        logger.info('USB device for %s reset successfully', selector)
        return True
    except usb.core.USBError as e:
        logger.warning('Failed to reset USB device for %s: %s', selector, e)
        return False
    finally:
        usb.util.dispose_resources(device)


async def tickle_rtl_tcp(remote_server):
    """
    Connect to rtl_tcp and change some tuner settings. This has proven to
    reset some receivers that are blocked and producing errors.
    """
    SET_FREQUENCY = 0x01
    SET_SAMPLERATE = 0x02

    remote_host, port = split_rtltcp_host(remote_server)
    remote_port = int(port) if port else 1234

    writer = None
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(remote_host, remote_port),
            timeout=5.0,
        )
        writer.write(pack(">BI", SET_FREQUENCY, int(88e6 + randrange(0, 20) * 1e6)))
        await writer.drain()
        await asyncio.sleep(0.2)
        writer.write(pack(">BI", SET_SAMPLERATE, 2048000))
        await writer.drain()
    except (OSError, asyncio.TimeoutError) as err:
        logger.debug('Could not tickle rtl_tcp at %s: %s', remote_server, err)
    finally:
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
