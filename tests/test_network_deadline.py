"""Network diagnostics must have a wall-clock bound, including DNS stalls."""
import runpy
import subprocess
from pathlib import Path


def test_probe_has_both_request_and_process_deadlines(monkeypatch):
    namespace = runpy.run_path(str(Path(__file__).parents[1] / 'docker/runner/netcheck.py'))
    def stalled(argv, **kwargs):
        assert '--max-time' in argv and '--connect-timeout' in argv
        limit = float(argv[argv.index('--max-time') + 1])
        assert kwargs['timeout'] == limit + 1
        raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
    monkeypatch.setattr(subprocess, 'run', stalled)
    result = namespace['_probe']('model_gateway', 'https://example.test/private')
    assert result['ok'] is False and result['error'] == 'request_timeout'
    assert 'private' not in str(result)
