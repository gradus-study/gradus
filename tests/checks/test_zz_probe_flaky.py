"""Temporary probe for the flaky-test report; never merged."""
import os
import random


def test_zz_probe_fails_on_first_attempt():
    assert os.environ.get("GITHUB_RUN_ATTEMPT", "1") != "1"


def test_zz_probe_fails_half_the_time():
    assert random.SystemRandom().random() < 0.5
