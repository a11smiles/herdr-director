#!/usr/bin/env bash
d=${0%/*}; [ "$d" = "$0" ] && d=.; "$BASH" "$d/launch.sh" no-scripted-replace block || exit 2
