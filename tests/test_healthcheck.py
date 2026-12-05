import os
import signal
import subprocess
import tempfile
import unittest
from pathlib import Path

from gateway import healthcheck


class HealthcheckTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.dir.name, 'strikes')
        self.kills = []

    def tearDown(self):
        self.dir.cleanup()

    def run_check(self, health, docker, strikes=3):
        return healthcheck.check(
            health=lambda: health, docker=lambda: docker,
            kill=lambda pid, sig: self.kills.append((pid, sig)),
            state=self.state, strikes=strikes)

    def strikes(self):
        return Path(self.state).read_text(encoding='ascii')

    def test_healthy_resets_counter(self):
        Path(self.state).write_text('2', encoding='ascii')
        self.assertEqual(self.run_check(True, False), 0)
        self.assertEqual(self.strikes(), '0')
        self.assertEqual(self.kills, [])

    def test_unhealthy_with_docker_reachable_never_kills(self):
        Path(self.state).write_text('2', encoding='ascii')
        for _ in range(5):
            self.assertEqual(self.run_check(False, True), 1)
        self.assertEqual(self.strikes(), '0')
        self.assertEqual(self.kills, [])

    def test_kill_only_on_third_consecutive_docker_failure(self):
        self.assertEqual(self.run_check(False, False), 1)
        self.assertEqual(self.run_check(False, False), 1)
        self.assertEqual(self.kills, [])
        self.assertEqual(self.strikes(), '2')
        self.assertEqual(self.run_check(False, False), 1)
        self.assertEqual(self.kills, [(1, signal.SIGTERM)])

    def test_recovery_between_failures_restarts_count(self):
        self.run_check(False, False)
        self.run_check(False, False)
        self.run_check(True, False)
        self.run_check(False, False)
        self.run_check(False, False)
        self.assertEqual(self.kills, [])

    def test_garbage_or_missing_state_counts_from_zero(self):
        Path(self.state).write_text('junk', encoding='ascii')
        self.run_check(False, False)
        self.assertEqual(self.strikes(), '1')
        os.unlink(self.state)
        self.run_check(False, False)
        self.assertEqual(self.strikes(), '1')

    def test_unwritable_state_still_reports_unhealthy(self):
        state = os.path.join(self.dir.name, 'missing-dir', 'strikes')
        rc = healthcheck.check(health=lambda: False, docker=lambda: False,
                               kill=lambda *a: self.kills.append(a), state=state)
        self.assertEqual(rc, 1)
        self.assertEqual(self.kills, [])

    def test_docker_ok_follows_return_code_and_errors(self):
        calls = []

        def run(argv, **kwargs):
            calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, '29.1.0\n', '')

        self.assertTrue(healthcheck.docker_ok(run))
        self.assertEqual(calls[0][0][:2], ['docker', 'version'])
        self.assertEqual(calls[0][1]['timeout'], 3.0)
        self.assertFalse(healthcheck.docker_ok(
            lambda argv, **kw: subprocess.CompletedProcess(argv, 1, '', 'Cannot connect')))

        def timeout(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 3)

        def missing(argv, **kw):
            raise FileNotFoundError('docker')

        self.assertFalse(healthcheck.docker_ok(timeout))
        self.assertFalse(healthcheck.docker_ok(missing))

    def test_health_ok_requires_ok_true(self):
        self.assertFalse(healthcheck.health_ok('http://127.0.0.1:9/health', timeout=0.5))


if __name__ == '__main__':
    unittest.main()
