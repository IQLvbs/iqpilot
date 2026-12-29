# Copyright © IQ.Lvbs, part of Project Teal Lvbs, All Rights Reserved, licensed under https://iqlvbs.com/terms
"""Verified entry point for the native flat-navsplit runner."""
from iqpilot._proprietary_loader import load_private_module

load_private_module(__name__, "iqpilot_private.context.iqmodel_runtime")
