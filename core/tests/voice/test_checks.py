import numpy as np

from clark.voice import checks


def test_echo_check_fails_on_a_dead_microphone():
    assert checks.echo_verdict(np.zeros(16000, dtype=np.float32), "")[0] == 1  # muted: proves nothing
    assert checks.echo_verdict(np.full(16000, 1e-4, dtype=np.float32), "")[0] == 0
    assert checks.echo_verdict(np.full(16000, 1e-4, dtype=np.float32), "불 켜")[0] == 1
