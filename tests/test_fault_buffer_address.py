import unittest
from io import BytesIO

from PyQt5.QtCore import QCoreApplication
from openpyxl import load_workbook

from RS_handler import FaultsBuffer, RsWorker
from main_window import build_nvm_workbook


class FaultBufferAddressTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def test_buffer_read_starts_at_fixed_nvm_address(self):
        worker = RsWorker()
        requests = []

        def read_word(address, priority=50):
            requests.append(('word', address))
            return '0000'

        def read_byte(address, priority=50):
            requests.append(('byte', address))
            return '0E'

        worker.handler.read_word = read_word
        worker.handler.read_byte = read_byte
        worker.read_fbuffs()

        self.assertEqual(requests, [])
        self.assertEqual(worker._fb_current_address, 0x1000)

    def test_current_buffer_follows_pointer_from_parameter_table(self):
        worker = RsWorker()
        words = []
        bytes_read = []
        results = []
        worker.handler.read_word = lambda address, priority=50: (
            words.append(address) or {0x2084: '299C', 0x29A6: 'C000', 0xC000: '1420'}[address]
        )
        worker.handler.read_byte = lambda address, priority=50: (
            bytes_read.append(address) or '34'
        )
        worker.sig_current_fault_buffer.connect(
            lambda address, buffer, raw: results.append((address, buffer.fault_code, raw)))

        worker.read_current_fault_buffer()

        self.assertEqual(words, [0x2084, 0x29A6, 0xC000])
        self.assertEqual(bytes_read, list(range(0x1420, 0x1480, 2)))
        self.assertEqual(results, [(0x1420, 0x34, ['34'] * 48)])

    def test_current_buffer_accepts_even_address_inside_ring(self):
        worker = RsWorker()
        worker.handler.read_word = lambda address, priority=50: {
            0x2084: '299C', 0x29A6: 'C000', 0xC000: '1422'
        }[address]
        addresses = []
        worker.handler.read_byte = lambda address, priority=50: (
            addresses.append(address) or '00')
        pointers = []
        worker.sig_current_fault_pointer.connect(lambda *values: pointers.append(values))
        worker.read_current_fault_buffer()

        self.assertEqual(addresses[0], 0x1422)
        self.assertEqual(len(addresses), FaultsBuffer.SIZE)
        self.assertEqual(pointers, [(0x299C, 0x29A6, 0xC000, 0x1422, '')])

    def test_current_buffer_reads_odd_ram_parameter_by_bytes(self):
        worker = RsWorker()
        words = []
        worker.handler.read_word = lambda address, priority=50: (
            words.append(address) or {
            0x2084: '299C', 0x29A6: 'C559', 0x29A2: 'C500'
        }[address])
        bytes_read = []
        worker.handler.read_byte = lambda address, priority=50: (
            bytes_read.append(address) or {
            0xC559: '20', 0xC55A: '14'
        }[address]
        )
        worker.read_fault_buffer = lambda address, priority=50: (['00'] * 48, address + 96)
        pointers = []
        worker.sig_current_fault_pointer.connect(lambda *values: pointers.append(values))
        results = []
        worker.sig_current_fault_buffer.connect(lambda address, *_: results.append(address))

        worker.read_current_fault_buffer()

        self.assertEqual(words, [0x2084, 0x29A6, 0x29A2])
        self.assertEqual(bytes_read, [0xC559, 0xC55A])
        self.assertEqual(results, [0x1420])
        self.assertEqual(pointers[0][4], 'Байты C559H: 20 14; BITE +6H → C500H')

    def test_current_buffer_rejects_odd_nvm_address(self):
        worker = RsWorker()
        worker.handler.read_word = lambda address, priority=50: {
            0x2084: '299C', 0x29A6: 'C000', 0xC000: '1313'
        }[address]
        errors = []
        worker.sig_current_fault_buffer_error.connect(errors.append)

        worker.read_current_fault_buffer()

        self.assertEqual(errors, [
            'Адрес 1313H нечётный: по СММ доступны только чётные адреса'])

    def test_ring_covers_only_42_complete_records(self):
        self.assertEqual(RsWorker.next_fault_memory_address(0x1FBE), 0x1000)
        with self.assertRaises(ValueError):
            RsWorker.next_fault_memory_address(0x1FC0)

    def test_fault_byte_timeout_retries_same_address(self):
        worker = RsWorker()
        addresses = []

        def read_byte(address, priority=50):
            addresses.append(address)
            return None if len(addresses) == 1 else '2F'

        worker.handler.read_byte = read_byte
        worker._fb_in_progress = True
        worker._fb_current_address = 0x11D6
        worker._fb_step()

        self.assertEqual(addresses, [0x11D6, 0x11D6])
        self.assertEqual(worker._fb_current_raw, ['2F'])
        self.assertEqual(worker._fb_current_address, 0x11D8)

    def test_read_error_stops_buffer_read(self):
        worker = RsWorker()
        worker.read_fbuffs()
        worker.handler.read_byte = lambda address, priority=50: None
        errors = []
        worker.sig_error.connect(errors.append)

        worker._fb_step()

        self.assertEqual(len(errors), 1)
        self.assertFalse(worker._fb_in_progress)

    def test_unsupported_legacy_constants_are_not_read(self):
        worker = RsWorker()
        requests = []
        worker.handler.read_word = lambda address, priority=50: requests.append(address)
        errors = []
        worker.sig_error.connect(errors.append)

        worker.slot_get_consts()

        self.assertEqual(requests, [])
        self.assertIn('Адреса констант не подтверждены', errors[0])

    def test_bite_matrix_starts_at_parameter_table_pointer(self):
        worker = RsWorker()
        word_addresses = []
        byte_addresses = []

        def read_word(address, priority=50):
            word_addresses.append(address)
            return {0x2084: '299C', 0x29A2: 'C559'}[address]

        def read_byte(address, priority=50):
            byte_addresses.append(address)
            return '0E' if address == 0xC559 else '00'

        worker.handler.read_word = read_word
        worker.handler.read_byte = read_byte
        matrices = []
        worker.sig_bite_matrix.connect(matrices.append)

        worker.poll_bite_matrix()

        self.assertEqual(word_addresses, [0x2084, 0x29A2])
        self.assertEqual(byte_addresses, list(range(0xC559, 0xC559 + 14)))
        self.assertEqual(matrices, [0x0E])

    def test_etc_read_follows_parameter_pointer_and_reads_two_words(self):
        worker = RsWorker()
        addresses = []
        replies = {0x2084: '299C', 0x29A8: 'C560', 0xC560: '1234', 0xC562: 'ABCD'}

        def read_word(address, priority=50):
            addresses.append(address)
            return replies[address]

        worker.handler.read_word = read_word
        results = []
        worker.sig_etc_result.connect(lambda *args: results.append(args))

        worker.slot_read_etc()

        self.assertEqual(addresses, [0x2084, 0x29A8, 0xC560, 0xC562])
        self.assertEqual(results, [(0xC560, 0x1234, 0xABCD)])

    def test_etc_read_reports_missing_high_word(self):
        worker = RsWorker()
        replies = {0x2084: '299C', 0x29A8: 'C560', 0xC560: '1234'}
        worker.handler.read_word = lambda address, priority=50: replies.get(address)
        errors = []
        worker.sig_etc_error.connect(errors.append)

        worker.slot_read_etc()

        self.assertEqual(errors, ['No reply for ETC word at C562H'])

    def test_software_identity_follows_three_parameter_pointers(self):
        worker = RsWorker()
        word_addresses = []
        byte_addresses = []
        words = {
            0x2084: '299C',
            0x299E: 'C600',
            0x299C: 'C610',
            0x2A1E: 'C620',
            0xC620: 'C8F0',
        }
        bytes_ = {0xC600: '43', 0xC601: '41', 0xC610: '36', 0xC611: '30'}

        def read_word(address, priority=50):
            word_addresses.append(address)
            return words[address]

        def read_byte(address, priority=50):
            byte_addresses.append(address)
            return bytes_[address]

        worker.handler.read_word = read_word
        worker.handler.read_byte = read_byte
        results = []
        worker.sig_software_identity.connect(lambda *args: results.append(args))

        worker.slot_read_software_identity()

        self.assertEqual(results, [('AC', '06', 'C8F0H')])
        self.assertEqual(word_addresses, [
            0x2084, 0x299E, 0x2084, 0x299C, 0x2084, 0x2A1E, 0xC620,
        ])
        self.assertEqual(byte_addresses, [0xC600, 0xC601, 0xC610, 0xC611])

    def test_software_identity_reports_unreadable_ascii(self):
        worker = RsWorker()
        worker.handler.read_word = lambda address, priority=50: {
            0x2084: '299C', 0x299E: 'C600',
        }[address]
        worker.handler.read_byte = lambda address, priority=50: None
        errors = []
        worker.sig_software_identity_error.connect(errors.append)

        worker.slot_read_software_identity()

        self.assertEqual(errors, ['No reply for SW_LINK_NUMBER at C600H'])

    def test_nvm_export_uses_physical_addresses(self):
        book = build_nvm_workbook(['FF', '0E', '2F'] + ['00'] * 45)
        sheet = book['NVM raw']

        self.assertEqual(sheet['A2'].value, '1000H')
        self.assertEqual(sheet['B3'].value, '0E')
        self.assertEqual(sheet['A4'].value, '1004H')
        self.assertEqual(sheet['C2'].value, 0)

    def test_shared_byte_fields_and_flight_leg(self):
        raw = ['00', 'AF', '01', '02', '03', '04'] + ['00'] * 42
        buffer = FaultsBuffer(raw)

        self.assertEqual(buffer.intermittent_count, 7)
        self.assertTrue(buffer.bbj_sel_in)
        self.assertEqual(buffer.flight_leg_counter, 0x04030201)

        row = build_nvm_workbook(raw).active
        self.assertEqual(row['E2'].value, 7)
        self.assertEqual(row['F2'].value, 1)
        self.assertEqual(row['G2'].value, 0)
        self.assertEqual(row['H2'].value, 0x04030201)

    def test_relative_flight_legs_ignore_empty_buffers_and_keep_full_age(self):
        def record(code, leg):
            data = bytearray(48)
            data[0] = code
            data[2:6] = leg.to_bytes(4, 'little')
            return [f'{byte:02X}' for byte in data]

        raw = record(255, 0) + record(30, 892) + record(30, 991) + record(15, 1000)
        raw += ['00'] * 48
        book = build_nvm_workbook(raw)
        sheet = book['Fault buffers']

        self.assertIsNone(sheet['G2'].value)
        self.assertEqual(sheet['G3'].value, 108)
        self.assertEqual(sheet['H3'].value, 892)
        self.assertEqual(sheet['G4'].value, 9)
        self.assertEqual(sheet['G5'].value, 0)
        self.assertIsNone(sheet['G6'].value)

    def test_export_has_separate_decoding_sheets(self):
        raw = bytearray(48)
        raw[10:13] = (4 << 5).to_bytes(3, 'little')
        raw[13:16] = (1 << 23).to_bytes(3, 'little')
        raw[30:32] = (0x8001).to_bytes(2, 'little')
        raw[42:44] = (0x8000).to_bytes(2, 'little')
        book = build_nvm_workbook([f'{byte:02X}' for byte in raw])
        output = BytesIO()
        book.save(output)
        output.seek(0)
        saved = load_workbook(output)
        self.assertEqual(saved.sheetnames,
                         ['Fault buffers', 'DISC_INFO1', 'DISC_INFO2',
                          'Fault words', 'NVM raw'])
        summary = saved['Fault buffers']
        self.assertEqual(summary['J2'].value, '000080')
        self.assertTrue(all(
            cell.alignment.horizontal == 'center' and cell.alignment.vertical == 'center'
            for cell in summary[2]
        ))
        self.assertEqual(summary['J2'].hyperlink.location, "'DISC_INFO1'!A2")
        self.assertEqual(summary['K2'].hyperlink.location, "'DISC_INFO2'!A2")
        self.assertEqual(summary['S2'].hyperlink.location, "'Fault words'!A2")
        self.assertEqual(summary['Y2'].hyperlink.location, "'Fault words'!A98")
        self.assertEqual(summary.max_row, 2)
        disc1 = saved['DISC_INFO1']
        self.assertEqual(disc1['F7'].value, 'Flight Mode')
        self.assertEqual(disc1['G7'].value, '4 = CRUISE')
        self.assertEqual(disc1['A2'].alignment.vertical, 'center')
        self.assertEqual(disc1['A2'].alignment.horizontal, 'center')
        self.assertIn('A2:A21', {str(item) for item in disc1.merged_cells.ranges})
        self.assertIn('D2:D21', {str(item) for item in disc1.merged_cells.ranges})
        self.assertEqual(disc1['A2'].border.left.style, 'thin')
        self.assertEqual(disc1['E2'].border.right.style, 'thin')
        self.assertIsNone(disc1['G7'].fill.patternType)
        disc2 = saved['DISC_INFO2']
        self.assertEqual(disc2['F25'].value, 'N2#2 Invalid')
        self.assertEqual(disc2['G25'].value, 'TRUE')
        self.assertIn('B2:B25', {str(item) for item in disc2.merged_cells.ranges})
        words = saved['Fault words']
        self.assertEqual(words['F2'].value, 'AUTO_CHANNEL_FAIL')
        self.assertEqual(words['G2'].value, 'TRUE')
        self.assertEqual(words['F113'].value, 'PNL_FAIL_FG')
        self.assertEqual(words['G113'].value, 'TRUE')
        self.assertIn('C2:C17', {str(item) for item in words.merged_cells.ranges})
        self.assertIn('D98:D113', {str(item) for item in words.merged_cells.ranges})
        self.assertEqual(words.auto_filter.ref, 'A1:G113')
        self.assertEqual(saved['NVM raw']['B12'].value, '80')

    def test_export_has_one_blank_row_between_buffers(self):
        book = build_nvm_workbook(['00'] * 96)
        self.assertIsNone(book['DISC_INFO1']['A22'].value)
        self.assertEqual(book['DISC_INFO1']['A23'].value, 1)
        self.assertIsNone(book['DISC_INFO2']['A26'].value)
        self.assertEqual(book['DISC_INFO2']['A27'].value, 1)
        self.assertIsNone(book['Fault words']['A114'].value)
        self.assertEqual(book['Fault words']['A115'].value, 1)


if __name__ == '__main__':
    unittest.main()
