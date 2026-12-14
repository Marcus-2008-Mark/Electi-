#!/usr/bin/env bash
# Source this before running Electi: . ./env.sh
# Provides libGLU/libspooles/openmpi and friends for gmsh and ccx.
ELECTI_VENDOR_LIB="${ELECTI_VENDOR_LIB:-/home/z/my-project/scripts/vendor/lib}"
export LD_LIBRARY_PATH="$ELECTI_VENDOR_LIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
