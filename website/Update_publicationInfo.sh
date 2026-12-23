#!/bin/sh
set -eu
exec siftra update --stage catalog "$@"
