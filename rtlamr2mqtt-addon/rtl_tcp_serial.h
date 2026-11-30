/* Exact serial selection for the bundled rtl_tcp (rtl-sdr v2.0.3).
 * Unlike verbose_device_search(), this never treats a serial as an index
 * or accepts a prefix/suffix match. Re-evaluated by every rtl_tcp process.
 */
static int rtlamr_device_by_serial(const char *wanted)
{
	uint32_t i, count = rtlsdr_get_device_count();
	int found = -1;
	char serial[256];

	for (i = 0; i < count; i++) {
		if (rtlsdr_get_device_usb_strings(i, NULL, NULL, serial) != 0) {
			fprintf(stderr, "Cannot read RTL-SDR serial at index %u\n", i);
			return -1;
		}
		if (strcmp(serial, wanted) != 0)
			continue;
		if (found >= 0) {
			fprintf(stderr, "Duplicate RTL-SDR serial: %s\n", wanted);
			return -1;
		}
		found = (int)i;
	}
	if (found < 0)
		fprintf(stderr, "No RTL-SDR with exact serial: %s\n", wanted);
	return found;
}

/* Check the opened handle too, before rtl_tcp configures or streams from it. */
static int rtlamr_verify_serial(rtlsdr_dev_t *device, const char *wanted)
{
	char serial[256];

	if (rtlsdr_get_usb_strings(device, NULL, NULL, serial) != 0 ||
	    strcmp(serial, wanted) != 0) {
		fprintf(stderr, "Opened RTL-SDR does not match serial: %s\n", wanted);
		return -1;
	}
	return 0;
}
