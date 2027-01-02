#!/usr/bin/env bash
# Copyright (c) 2026 IQ.Lvbs. All rights reserved. https://iqlvbs.com/terms

export OMP_NUM_THREADS=1
export MKL_NUM_THREADS=1
export NUMEXPR_NUM_THREADS=1
export OPENBLAS_NUM_THREADS=1
export VECLIB_MAXIMUM_THREADS=1

export MSM_PRIORITY=0

export MEOW_BG_SPLIT=4
export MEOW_BG_EVERY=1

if [ -z "$AGNOS_VERSION" ]; then
  export AGNOS_VERSION="IQ.OS 5.1.3"
fi

if [ -z "$AGNOS_COMPAT_VERSIONS" ]; then
  export AGNOS_COMPAT_VERSIONS=""
fi

export IQOS_REQUIRED_CAPABILITIES="iqheph_t iqble_t iqreason_t iqegpu_t iqdrive_t iqengage"

export STAGING_ROOT="/data/safe_staging"

FAST_RESTART=off
FAST_RESTART_ON_FILE=/data/iqos_kexec_on

# IQ.OS, updated and the publisher source this file for AGNOS_VERSION; sourcing must stop here with no side effects.
