import importlib.util
import unittest

from rkt_control.supervisor_math import arithmetic


class ArithmeticTests(unittest.TestCase):
    def test_multi_stage_calculation_checks_each_assertion(self):
        draft = '100 + 50 = 150; 150 × 0.19 = 29; 150 + 28.5 = 178.5'
        self.assertEqual(arithmetic(draft), [
            {'expression': '150 * 0.19', 'reported': '29', 'exact': '57/2'}
        ])
        self.assertEqual(arithmetic('2^3 = 8 = 10 / 2'), [
            {'expression': '8', 'reported': '10 / 2', 'exact': '8'}
        ])
        self.assertEqual(arithmetic('0.1 + 0.2 = 3e-1; 22 / 7 ≈ 3.14'), [])

    def test_ignores_code_and_unsupported_or_unbounded_claims(self):
        self.assertEqual(arithmetic('```python\n1 + 2 = 99\n```\n'
                                    'call(2) = 2; 9 / 0 = 0; y = 10; '
                                    '2 ** 10000 = 1; if 20 == 21'), [])
        self.assertEqual(arithmetic('1,000 + 20 = 1020; sin(x) + 1 = 2; 7 = 4 + sqrt(9)'), [])

    @unittest.skipUnless(importlib.util.find_spec('sympy'), 'requires SymPy')
    def test_deep_checks_radicals_and_explicit_symbolic_identities(self):
        self.assertEqual(arithmetic('sqrt(9) + sqrt(16) = 8'), [])
        self.assertEqual(arithmetic('sqrt(9) + sqrt(16) = 8', mode='deep')[0]['exact'], '7')
        self.assertEqual(arithmetic('(x+1)^2 ≡ x^2 + 2*x + 1', mode='deep'), [])
        bad = arithmetic('(x+1)^2 ≡ x^2 + 1', mode='deep')
        self.assertEqual(len(bad), 1)
        self.assertIn('2*x', bad[0]['exact'])
        self.assertEqual(arithmetic('x + 1 = 2*x; sqrt(2e90) = 1', mode='deep'), [])
