#!/bin/sh
# Reload udev rules after MX5-flex's udev rule is installed or removed.
# Called by the .deb and .rpm package scripts; never fail the package manager.
if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload-rules 2>/dev/null || true
    udevadm trigger --subsystem-match=usb 2>/dev/null || true
fi
exit 0
