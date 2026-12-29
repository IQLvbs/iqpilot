#!/usr/bin/env bash

sudo nmcli connection reload

sudo systemctl stop ModemManager
nmcli con down lte
nmcli con down blue-prime

LTE_SH=/usr/iq/lte/lte.sh
[ -x "$LTE_SH" ] || LTE_SH=/usr/comma/lte/lte.sh
"$LTE_SH" stop_blocking
"$LTE_SH" start

sudo systemctl restart NetworkManager
sudo ModemManager --debug
