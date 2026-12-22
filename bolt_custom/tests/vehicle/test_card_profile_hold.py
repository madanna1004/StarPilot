"""card answers each fixed car-profile question once per cycle. The answers must be the ones it would compute."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import unittest

from opendbc.car import config_cache, gen_empty_fingerprint
from opendbc.car.config_cache import cached_config, held_config, hold_config, release_config
from opendbc.car.gm import aol, cancel_remap, feature_capabilities, values
from opendbc.car.gm.interface import CarInterface
from opendbc.car.gm.values import CAR
from openpilot.selfdrive.car.card import Car
from openpilot.starpilot.aol import transport_pause_session

ROOT = Path(__file__).resolve().parents[3]
BOLT = CAR.CHEVROLET_BOLT_CC_2018_2021

# Upstream tests of the code whose answers are now reused; pytest is only on the build server.
RELATED = [f'opendbc_repo/opendbc/car/gm/tests/test_{name}.py' for name in (
  'hotpath_configuration', 'steering_profile_cache', 'cancel_remap', 'bolt_acc_cc', 'bsm_control_flags', 'aol_registry',
  'ordinary_camera', 'ordinary_cc', 'conventional_pedal_disabled', 'disabled_cc_stock')] + [
  'opendbc_repo/opendbc/car/tests/test_config_cache.py'] + [f'openpilot/selfdrive/car/tests/test_{name}.py' for name in (
  'bolt_cc_integration', 'card_realtime_loop')] + [f'openpilot/starpilot/aol/tests/test_{name}.py' for name in (
  'bolt_profile_cache', 'bolt_recorded_source_gaps', 'gm', 'gm_cancel_remap', 'gm_card_source_gap', 'gm_cold_main_recovery',
  'gm_diagnostic_fast_path', 'gm_held_brake_successor', 'gm_held_native', 'gm_main_level_contract', 'gm_main_response',
  'gm_parked_startup', 'gm_pedal_order', 'gm_qualification_cache', 'gm_startup_continuity', 'gm_startup_main',
  'gm_steering_receive_order', 'gm_successful_rearm')]


def params(candidate, *, pedal=False, camera=False, removed=False, alpha_long=False):
  fingerprint = gen_empty_fingerprint()
  if removed:
    fingerprint[0].update({0x184: 8, 0x34A: 5, 0x348: 5, 0xC9: 8, 0x1C4: 8, 0x1E1: 7, 0x1F5: 8, 0xBD: 7, 0x232: 8, 0x3D1: 8, 0xBE: 6})
  else:
    fingerprint[2][0x320] = 8
  if camera:
    fingerprint[2][0x180] = 4
  if pedal:
    fingerprint[0][0x201] = 6
  return CarInterface.get_params(candidate, fingerprint, [], alpha_long, False, False)


def questions():
  """Every reused function, with each of its optional arguments."""
  found = []
  for module in (values, feature_capabilities, cancel_remap, aol, transport_pause_session):
    for name, check in vars(module).items():
      code = getattr(check, '__code__', None)
      if getattr(check, '__module__', '') != module.__name__ or code is None or code.co_filename != config_cache.__file__:
        continue
      original = check.__wrapped__
      options = original.__code__.co_varnames[1:original.__code__.co_argcount + original.__code__.co_kwonlyargcount]
      found += [(name, check, {})] + [(name, check, {option: value}) for option in options for value in (False, True)]
  return found


QUESTIONS = questions()


def answers(cp):
  result = {}
  for name, check, options in QUESTIONS:
    try:
      value = check(cp, **options)
    except Exception as error:  # an unusual profile may refuse; it must refuse the same way
      value = type(error).__name__
    result[(name, *options.items())] = value
  return result


def held_answers(cp):
  hold_config(cp)
  try:
    return answers(cp), answers(cp)
  finally:
    release_config()


class TestHeldProfile(unittest.TestCase):
  def tearDown(self):
    release_config()

  def test_the_reused_functions_are_found(self):
    names = {name for name, _, _ in QUESTIONS}
    self.assertGreaterEqual(len(names), 49)
    self.assertLessEqual({'is_bolt_pedal_profile', 'camera_acc_pedal_profile', 'control_flags', 'longitudinal_supported',
                          'enabled', 'qualified_gm', 'cp_identity'}, names)
    self.assertEqual({option for _, _, options in QUESTIONS for option in options}, {'stock_only', 'longitudinal'})

  def test_same_answers_for_every_gm_car(self):
    compared = 0
    for candidate in CAR:
      for setup in ({}, {'pedal': True}, {'pedal': True, 'camera': True}, {'pedal': True, 'removed': True}, {'alpha_long': True}):
        try:
          cp = params(candidate, **setup)
        except Exception:  # this car has no such setup
          continue
        with self.subTest(car=candidate, setup=setup):
          expected = answers(cp)
          self.assertEqual(held_answers(cp), (expected, expected))
          compared += 1
    self.assertGreater(compared, 100)

  def test_this_car_is_recognised(self):
    cp = params(BOLT, pedal=True, camera=True)
    first, second = held_answers(cp)
    self.assertTrue(first[('is_bolt_pedal_profile',)] and first[('qualified_gm',)] and first[('longitudinal_supported',)])
    self.assertEqual(first, second)

  def test_a_changed_profile_is_answered_afresh_in_the_next_cycle(self):
    changes = (('brand', 'hyundai'), ('carFingerprint', 'unknown'), ('flags', 0), ('passive', True), ('dashcamOnly', True), ('notCar', True),
               ('pcmCruise', True), ('openpilotLongitudinalControl', False), ('networkLocation', 'gateway'), ('safetyParam', 0),
               ('safetyModel', 'noOutput'), ('safetyConfigs', []), ('alternativeExperience', 96))
    for field, value in changes:
      with self.subTest(field=field):
        cp = params(BOLT, pedal=True, camera=True)
        before, _ = held_answers(cp)
        setattr(cp.safetyConfigs[0] if field in ('safetyParam', 'safetyModel') else cp, field, value)
        after, _ = held_answers(cp)
        self.assertEqual(after, answers(cp))
        self.assertNotEqual(after, before)

  def test_asked_once_while_the_profile_stays_the_same(self):
    calls = []

    @held_config
    def check(cp, *, stock_only=False):
      calls.append(stock_only)
      return cp.brand == 'gm' and not stock_only

    cp = params(BOLT, pedal=True, camera=True)
    for _ in range(3):
      hold_config(cp)
      self.assertTrue(check(cp) and check(cp) and not check(cp, stock_only=True))
      release_config()
    self.assertEqual(calls, [False, True])
    self.assertTrue(check(cp))  # outside a cycle nothing is reused
    self.assertEqual(len(calls), 3)

  def test_only_the_held_object_is_answered_from_memory(self):
    @held_config
    def held(cp):
      return str(cp.brand)

    @cached_config
    def cached(cp):
      return cp.brand == 'gm'

    cp = params(BOLT, pedal=True, camera=True)
    other = cp.copy()
    hold_config(cp)
    self.assertEqual((held(cp), held(other), cached(cp), cached(other), cached(cp.as_reader())), ('gm', 'gm', True, True, True))
    other.brand = 'ford'
    self.assertEqual((held(cp), held(other), cached(cp), cached(other)), ('gm', 'ford', True, False))
    for unusual in (None, object(), cp.as_reader()):
      hold_config(unusual)
      self.assertIsNone(config_cache._held)

  def test_errors_and_unusual_arguments_pass_through(self):
    @held_config
    def check(cp, allowed):
      if cp.passive:
        raise ValueError('refused')
      return str(cp.brand) in allowed

    cp = params(BOLT, pedal=True, camera=True)
    hold_config(cp)
    self.assertTrue(check(cp, ['gm']))
    self.assertFalse(check(cp, ['ford']))
    cp.passive = True
    hold_config(cp)
    for _ in range(2):
      with self.assertRaisesRegex(ValueError, 'refused'):
        check(cp, ('gm',))


class TestCardCycle(unittest.TestCase):
  def run_step(self, cp, fail=False):
    seen = []

    class Shell(Car):
      def __init__(self):
        self.CP, self.aol_card_intent = cp, None

      def _step(self):
        seen.append(config_cache._held is not None and config_cache._held[0] is cp)
        if fail:
          raise RuntimeError('step failed')

    try:
      Shell().step()
    finally:
      self.assertIsNone(config_cache._held)
    return seen

  def test_held_for_one_cycle_only(self):
    cp = params(BOLT, pedal=True, camera=True)
    self.assertEqual(self.run_step(cp), [True])
    with self.assertRaisesRegex(RuntimeError, 'step failed'):
      self.run_step(cp, fail=True)
    cp.brand = 'hyundai'
    self.assertEqual(self.run_step(cp), [False])  # other makes run as before


class TestRelatedUpstream(unittest.TestCase):
  @unittest.skipIf(importlib.util.find_spec('pytest') is None, 'pytest is only on the build server')
  def test_upstream_tests_of_the_reused_functions(self):
    missing = [path for path in RELATED if not (ROOT / path).is_file()]
    self.assertEqual(missing, [])
    run = subprocess.run([sys.executable, '-m', 'pytest', '-q', '--import-mode=importlib', *RELATED], cwd=ROOT, capture_output=True, text=True)
    self.assertEqual(run.returncode, 0, run.stdout[-6000:] + run.stderr[-1500:])


if __name__ == '__main__':
  unittest.main()
