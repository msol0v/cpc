import unittest

import DISC_INFO


class DiscSourceTests(unittest.TestCase):
    def test_arinc_057_uses_output_fields(self):
        rows = DISC_INFO.decode_arinc_disc_info(1, 0)
        self.assertEqual(rows[-1][0:2], ('18–19', 'CPALT SOURCE'))
        self.assertNotIn('DADC#1 Inactive', [row[1] for row in rows])
        self.assertNotIn('PALT#1 Invalid', [row[1] for row in rows])

    def test_rs_record_keeps_all_24_bits(self):
        rows = DISC_INFO.decode_disc_info(1, 1 << 23)
        self.assertEqual(rows[-1], ('24', 'N2#1 Invalid', 'TRUE'))

    def test_arinc_060_uses_first_19_nvm_names_provisionally(self):
        rows = DISC_INFO.decode_arinc_disc_info(2, (1 << 10) | (1 << 28))
        self.assertEqual(len(rows), 19)
        self.assertEqual(rows[0], ('1', 'CONNECT_ACT', 'TRUE'))
        self.assertEqual(rows[-1], ('19', 'PALT#2 Invalid', 'TRUE'))


if __name__ == '__main__':
    unittest.main()
