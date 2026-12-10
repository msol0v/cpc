import unittest
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace

from PyQt5.QtCore import QCoreApplication

from arinc_handler import ArincWorker, base8_to_int
from main_window import MainWindow
import uut_encode


class _PortStub:
    def __init__(self):
        self.writes = []

    def write(self, data):
        self.writes.append(bytes(data))


class ArincInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def test_default_words_have_expected_labels_and_odd_parity(self):
        words = uut_encode.default_uut_in_words()
        self.assertEqual(
            set(words),
            {'203', '204', '206', '220', '344', '346', '107', '127', '271'},
        )
        for label, encoded in words.items():
            word = int(encoded, 16)
            self.assertEqual(word & 0xFF, base8_to_int(label))
            self.assertEqual(word.bit_count() % 2, 1)

    def test_default_bnr_values_decode_back_to_cmm_values(self):
        words = uut_encode.default_uut_in_words()
        expected = {
            '203': (12, 8192.0),
            '204': (12, 7680.0),
            '220': (12, 7682.0),
            '206': (15, 50.0),
            '344': (15, 60.0),
            '346': (15, 21.0),
            '107': (13, 35000.0),
            '127': (13, 2000.0),
        }
        resolutions = {'206': 0.0625, '344': 0.015, '346': 0.015}
        for label, (lsb_bit, value) in expected.items():
            decoded = ArincWorker._decode_bnr(
                int(words[label], 16),
                lsb_bit=lsb_bit,
                resolution=resolutions.get(label, 1.0),
            )
            self.assertAlmostEqual(decoded['value'], value, places=3)
            self.assertEqual(decoded['ssm'], 0b11)

    def test_panel_fault_default_has_auto_selected(self):
        word = int(uut_encode.encode_271(), 16)
        self.assertEqual((word >> 10) & 0xFFFF, 0)
        self.assertEqual((word >> 26) & 1, 1)
        self.assertEqual((word >> 29) & 0x03, 0)

    def test_editing_input_values_applies_complete_set_atomically(self):
        class Item:
            def __init__(self, value):
                self.value = value

            def text(self):
                return self.value

            def setText(self, value):
                self.value = value

        defaults = uut_encode.default_uut_in_words()
        rows = [
            [Item(value) for value in (
                field.label, field.name, f'{field.default:g}', field.unit,
                defaults[field.label],
            )]
            for field in uut_encode.INPUT_FIELDS
        ]
        rows.append([Item(value) for value in ('271', 'PNL_FLT', '00A5', 'HEX', defaults['271'])])
        rows[6][2].setText('36000')
        rows[7][2].setText('14500')
        selected = []
        table = SimpleNamespace(
            item=lambda row, column: rows[row][column],
            blockSignals=lambda state: False,
            setCurrentCell=lambda row, column: selected.append((row, column)),
        )
        message = SimpleNamespace(setText=lambda value: None, setStyleSheet=lambda value: None)
        transmitted = []
        window = SimpleNamespace(
            ui=SimpleNamespace(
                input_table=table,
                panel_auto_selected=SimpleNamespace(isChecked=lambda: False),
                input_message=message,
            ),
            sig_change_uut_in_words=SimpleNamespace(emit=transmitted.append),
        )

        MainWindow.apply_inputs(window)

        self.assertEqual(len(transmitted), 1)
        self.assertEqual(set(transmitted[0]), set(defaults))
        self.assertEqual(rows[6][4].text(), uut_encode.encode_107(36000))
        self.assertEqual(rows[7][4].text(), uut_encode.encode_127(14500))
        panel = int(transmitted[0]['271'], 16)
        self.assertEqual((panel >> 10) & 0xFFFF, 0x00A5)
        self.assertEqual((panel >> 26) & 1, 0)

        rows[3][2].setText('1000')
        MainWindow.apply_inputs(window)
        self.assertEqual(len(transmitted), 1)
        self.assertEqual(selected, [(3, 2)])

    def test_timers_send_each_required_word_once(self):
        worker = ArincWorker('unused')
        self.assertEqual(worker.timer_50ms.interval(), 50)
        self.assertEqual(worker.timer_63ms.interval(), 63)
        self.assertEqual(worker.timer_100ms.interval(), 100)
        self.assertEqual(worker.timer_200ms.interval(), 200)

        worker.slot_change_uut_word(uut_encode.default_uut_in_words())
        worker.port = _PortStub()
        worker._connected = True

        worker.slot_timer_50ms()
        worker.slot_timer_63ms()
        worker.slot_timer_100ms()
        worker.slot_timer_200ms()

        commands = [data.decode().strip() for data in worker.port.writes]
        sent_words = [command.rsplit(' ', 1)[1] for command in commands]
        sent_labels = {f'{int(word, 16) & 0xFF:02X}' for word in sent_words}
        expected_labels = {
            f'{base8_to_int(label):02X}'
            for label in ('203', '204', '206', '220', '344', '346', '107', '127', '271')
        }
        self.assertEqual(len(commands), 9)
        self.assertTrue(all(command.startswith('send 1 ') for command in commands))
        self.assertEqual(sent_labels, expected_labels)

    def test_selected_port_is_confirmed_only_after_adapter_reply(self):
        worker = ArincWorker('COM77')
        self.assertEqual(worker._port_name, 'COM77')
        worker.port = _PortStub()
        verified = []
        worker.sig_port_verified.connect(verified.append)

        worker._process_line(b'wrong device\n')
        self.assertEqual(verified, [])

        worker._process_line(b'ver.USB-BSCMk1\n')
        self.assertEqual(verified, ['COM77'])
        self.assertTrue(worker._connected)
        self.assertIn(b'start 1\n', worker.port.writes)
        for timer in (worker.timer_50ms, worker.timer_63ms,
                      worker.timer_100ms, worker.timer_200ms):
            timer.stop()

    def test_received_output_word_reaches_ui_signal(self):
        worker = ArincWorker('unused')
        received = []
        worker.sig_output_word.connect(lambda label, word: received.append((label, word)))
        word = int(uut_encode.encode_107(35000), 16)

        worker.call_word_handler(base8_to_int('107'), word)

        self.assertEqual(received, [('107', word)])

    def test_label_152_reaches_ui_without_console_output(self):
        worker = ArincWorker('unused')
        received = []
        worker.sig_output_word.connect(lambda label, word: received.append((label, word)))
        output = StringIO()

        with redirect_stdout(output):
            worker.call_word_handler(base8_to_int('152'), 0x07380156)

        self.assertEqual(output.getvalue(), '')
        self.assertEqual(received, [('152', 0x07380156)])

    def test_labels_150_and_152_are_shown_in_other(self):
        class ValueLabel:
            def __init__(self):
                self.text = ''
                self.tooltip = ''

            def setText(self, value):
                self.text = value

            def setToolTip(self, value):
                self.tooltip = value

        labels = {'150': ValueLabel(), '152': ValueLabel()}
        window = SimpleNamespace(
            clock=SimpleNamespace(elapsed=lambda: 0),
            refresh_activity=lambda: None,
            arinc_last_rx_ms=None,
            ui=SimpleNamespace(output_labels=labels),
        )

        MainWindow.slot_output_word(window, '150', 0x80000116)
        MainWindow.slot_output_word(window, '152', 0x07380156)

        self.assertEqual(labels['150'].text, '≈ 0.00 SLFpm · SSM 00')
        self.assertEqual(labels['152'].text, '995.43 hPa · 14.43 psi')
        self.assertIn('14.438 psi', labels['152'].tooltip)
        self.assertIn('80000116H', labels['150'].tooltip)
        self.assertIn('07380156H', labels['152'].tooltip)

        MainWindow.slot_output_word(window, '152', (118561 << 10) | 0x56)
        self.assertEqual(labels['152'].text, '997.86 hPa · 14.47 psi')

        MainWindow.slot_output_word(window, '152', (118584 << 10) | 0x56)
        self.assertEqual(labels['152'].text, '998.06 hPa · 14.47 psi')

    def test_label_150_does_not_print_to_console(self):
        worker = ArincWorker('unused')
        output = StringIO()

        with redirect_stdout(output):
            worker.call_word_handler(base8_to_int('150'), 0x80000116)

        self.assertEqual(output.getvalue(), '')


if __name__ == '__main__':
    unittest.main()
