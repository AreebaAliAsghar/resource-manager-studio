# Builds the hand-written thermo driver. Used by the directory form of
# `resmgr check`, which runs:
#
#   make -C examples/handwritten/thermo CONTRACT_DIR=<dir with thermo_devctl.h> OUT=<output file> EXTRA_CFLAGS="<--cflags>"
#
# The single-file form needs no Makefile:
#
#   resmgr check examples/thermo.yaml --driver examples/handwritten/thermo/thermo_driver.c

CONTRACT_DIR ?= .
OUT          ?= thermo_resmgr
EXTRA_CFLAGS ?=

$(OUT): thermo_driver.c
	qcc -Vgcc_ntox86_64 -std=gnu11 -Wall -Wextra -O2 -I$(CONTRACT_DIR) $(EXTRA_CFLAGS) -o $(OUT) thermo_driver.c

.PHONY: $(OUT)
