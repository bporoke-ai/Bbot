"""Run only offline tutorial tests in a fresh interpreter, without site packages."""
from pathlib import Path
import sys
import unittest


def main():
    print('[OFFLINE QA] Simulated story and inventory. No game server.', flush=True)
    blocked = []

    def offline(event, args):
        if event.startswith(('socket.', 'subprocess.')) or event == 'os.system':
            blocked.append(event)
            raise RuntimeError(f'Offline test attempted {event}')

    sys.addaudithook(offline)
    tests = Path(__file__).resolve().parent
    sys.path.insert(0, str(tests.parent))
    suite = unittest.TestSuite()
    for pattern in ('test_story_*.py', 'test_first_shop_*.py', 'test_slava_*.py',
                    'test_parking_map.py', 'test_rental_flow.py', 'test_engine_start.py',
                    'test_kiosk_*.py', 'test_levelup_story.py'):
        group = unittest.defaultTestLoader.discover(str(tests), pattern=pattern)
        if not group.countTestCases():
            raise RuntimeError(f'No tests for {pattern}')
        suite.addTests(group)
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)
    print('Blocked calls:', blocked)
    passed = result.wasSuccessful() and not blocked and not result.skipped
    print('[OFFLINE QA]', 'PASS' if passed else 'FAIL', f'tests={result.testsRun}',
          'server_reward=not_tested')
    return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main())
