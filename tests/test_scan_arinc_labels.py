import unittest
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO

from PyQt5.QtCore import QCoreApplication

from arinc_handler import base8_to_int
from scan_arinc_labels import ScanWorker, print_result


class ScanArincLabelsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def test_known_and_unknown_labels_are_counted_from_both_channels(self):
        worker = ScanWorker('unused')
        worker._waiting_for_version = False
        for channel, label in ((1, '152'), (1, '377'), (2, '377')):
            word = base8_to_int(label).to_bytes(4, 'big')
            worker._process_line(b'dat' + str(channel).encode() + word + b'0000\n')

        self.assertEqual(worker.label_counts, Counter({'152': 1, '377': 2}))

    def test_table_is_sorted_by_octal_label(self):
        output = StringIO()
        with redirect_stdout(output):
            print_result(Counter({'377': 2, '057': 3, '152': 1}))

        self.assertLess(output.getvalue().index('057 |'), output.getvalue().index('152 |'))
        self.assertLess(output.getvalue().index('152 |'), output.getvalue().index('377 |'))
        self.assertIn('Итого слов: 6; меток: 3', output.getvalue())


if __name__ == '__main__':
    unittest.main()
