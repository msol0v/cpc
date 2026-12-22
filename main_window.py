"""Главное окно стенда CPC для CMM 21-33-21."""

import json
import math
import os

from PyQt5 import QtCore, QtWidgets
from PyQt5.QtCore import QThread, QTimer, pyqtSignal, pyqtSlot
from PyQt5.QtGui import QColor
from PyQt5.QtSerialPort import QSerialPortInfo
from PyQt5.QtWidgets import QDialog, QFileDialog, QMessageBox, QPlainTextEdit, QTableWidgetItem, QVBoxLayout

import DISC_INFO
import FAULT_WORDS
import uut_encode
from RS_handler import FaultsBuffer, RsWorker
from arinc_handler import ArincWorker
from fault_buffer_table import FAULT_BUFFER_HEADERS, fault_buffer_row, relative_flight_legs
from nvm_export import build_nvm_workbook
from service_ui import ServiceUi


BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def fault_name(code):
    return FAULT_WORDS.FAULT_NAMES[code] if 0 <= code < len(FAULT_WORDS.FAULT_NAMES) else '—'


class MainWindow(QtWidgets.QMainWindow):
    sig_connect_arinc_port = pyqtSignal(str)
    sig_connect_rs_port = pyqtSignal(str)
    sig_change_ofv = pyqtSignal(bool, bool, int)
    sig_r_nvram = pyqtSignal(bool, int)
    sig_read_etc = pyqtSignal()
    sig_read_current_fb = pyqtSignal()
    sig_read_software_identity = pyqtSignal()
    sig_w_nvram = pyqtSignal(bool, int, int)
    sig_change_uut_in_words = pyqtSignal(dict)
    sig_refresh_bite = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.ui = ServiceUi()
        self.ui.setup(self)
        self.fault_buffers = []
        self.flight_legs = []
        self.bite_matrix = None
        self.arinc_last_rx_ms = None
        self.rs_last_rx_ms = None
        self._software_identity_requested = False
        self.clock = QtCore.QElapsedTimer()
        self.clock.start()
        self.software_identity_timer = QTimer(self)
        self.software_identity_timer.setSingleShot(True)
        self.software_identity_timer.setInterval(1000)
        self.software_identity_timer.timeout.connect(self.request_software_identity)
        self.ofv_startup_timer = QTimer(self)
        self.ofv_startup_timer.setSingleShot(True)
        self.ofv_startup_timer.setInterval(300)
        self.ofv_startup_timer.timeout.connect(self.set_ofv_operational)
        self._waiting_for_first_p = True

        self.ports_path = os.path.join(BASE_DIR, 'ports.json')
        try:
            with open(self.ports_path, encoding='utf-8') as file:
                ports = json.load(file)
        except (OSError, ValueError):
            ports = {}
        self.arinc_port_name = ports.get('arinc-com', '')
        self.rs_port_name = ports.get('rs-422', '')
        self._requested_arinc_port = self.arinc_port_name
        self._pending_rs_port = None
        self.ui.arinc_connection.setText(f'○  ARINC  ·  {self.arinc_port_name or "not set"} · offline')
        self.ui.rs_connection.setText(f'○  RS-422  ·  {self.rs_port_name or "not set"} · offline')
        self.refresh_ports()
        self.ui.refresh_ports.clicked.connect(self.refresh_ports)
        self.ui.arinc_port_select.currentIndexChanged.connect(self.select_arinc_port)
        self.ui.rs_port_select.currentIndexChanged.connect(self.select_rs_port)
        self.ui.arinc_reconnect.clicked.connect(self.select_arinc_port)
        self.ui.rs_reconnect.clicked.connect(self.select_rs_port)

        self.arinc_thread = QThread(self)
        self.arinc_handler = ArincWorker(self.arinc_port_name)
        self.arinc_handler.moveToThread(self.arinc_thread)
        self.rs_thread = QThread(self)
        self.rs_handler = RsWorker()
        self.rs_handler.moveToThread(self.rs_thread)

        self.arinc_thread.started.connect(self.arinc_handler.slot_connect)
        self.sig_connect_arinc_port.connect(self.arinc_handler.slot_connect_port)
        self.sig_change_uut_in_words.connect(self.arinc_handler.slot_change_uut_word)
        self.arinc_handler.sig_connected.connect(self.slot_arinc_connected)
        self.arinc_handler.sig_port_verified.connect(self.slot_arinc_port_verified)
        self.arinc_handler.sig_port_failed.connect(self.slot_arinc_port_failed)
        self.arinc_handler.sig_bus_activity.connect(self.slot_bus_activity)
        self.arinc_handler.sig_output_word.connect(self.slot_output_word)
        self.arinc_handler.sig_error.connect(self.slot_handler_error)

        self.rs_thread.started.connect(self.rs_handler.start)
        self.sig_connect_rs_port.connect(self.rs_handler.slot_connect_port)
        self.sig_r_nvram.connect(self.rs_handler.slot_read)
        self.sig_read_etc.connect(self.rs_handler.slot_read_etc)
        self.sig_read_current_fb.connect(self.rs_handler.read_current_fault_buffer)
        self.sig_read_software_identity.connect(self.rs_handler.slot_read_software_identity)
        self.sig_w_nvram.connect(self.rs_handler.slot_write)
        self.sig_change_ofv.connect(self.rs_handler.slot_bite_change)
        self.sig_refresh_bite.connect(self.rs_handler.poll_bite_matrix)
        self.rs_handler.sig_rw_reply.connect(self.slot_rw_reply)
        self.rs_handler.sig_etc_result.connect(self.show_etc)
        self.rs_handler.sig_etc_error.connect(self.show_etc_error)
        self.rs_handler.sig_software_identity.connect(self.show_software_identity)
        self.rs_handler.sig_software_identity_error.connect(self.show_software_identity_error)
        self.rs_handler.sig_bite_matrix.connect(self.show_bite_matrix)
        self.rs_handler.sig_bite_unavailable.connect(self.show_bite_unavailable)
        self.rs_handler.sig_progress_read_buffs.connect(self.slot_read_progress)
        self.rs_handler.sig_show_fbuffs.connect(self.show_fbuffs)
        self.rs_handler.sig_current_fault_buffer.connect(self.show_current_fb)
        self.rs_handler.sig_current_fault_pointer.connect(self.show_current_fb_pointer)
        self.rs_handler.sig_current_fault_buffer_error.connect(self.show_current_fb_error)
        self.rs_handler.sig_error.connect(self.slot_handler_error)
        self.rs_handler.handler.sig_normal_resp.connect(self.slot_ofv_reply)
        self.rs_handler.handler.sig_response_received.connect(self.slot_rs_packet)
        self.rs_handler.handler.sig_port_opened.connect(self.slot_rs_port_opened)
        self.rs_handler.handler.sig_port_closed.connect(self.slot_rs_port_closed)
        self.rs_handler.sig_port_failed.connect(self.slot_rs_port_failed)

        self.ui.bite_refresh.clicked.connect(self.sig_refresh_bite.emit)
        self.ui.bite_search.textChanged.connect(self.filter_bite)
        self.ui.bite_filter.currentIndexChanged.connect(self.filter_bite)
        self.ui.bite_table.currentCellChanged.connect(self.show_bite_detail)
        self.ui.read_buffers.clicked.connect(self.rs_handler.read_fbuffs)
        self.ui.read_current_fb.clicked.connect(self.read_current_fb)
        self.ui.export_xlsx.clicked.connect(self.save_xlsx)
        self.ui.buffer_search.textChanged.connect(self.filter_buffers)
        self.ui.buffer_table.currentCellChanged.connect(self.show_buffer_detail)
        self.ui.buffer_table.cellDoubleClicked.connect(self.open_buffer_record)
        self.ui.buffer_fields.cellDoubleClicked.connect(self.open_buffer_field)
        self.ui.open_record.clicked.connect(self.open_selected_record)
        self.ui.read_button.clicked.connect(self.read_manual)
        self.ui.read_etc.clicked.connect(self.read_etc)
        self.ui.write_button.clicked.connect(self.write_manual)
        self.ui.reset_defaults.clicked.connect(self.restore_defaults)
        self.ui.apply_inputs.clicked.connect(self.apply_inputs)
        self.ui.input_table.itemChanged.connect(self.mark_inputs_pending)
        self.ui.panel_auto_selected.toggled.connect(self.mark_inputs_pending)
        self.ui.send_ofv.clicked.connect(self.send_ofv)

        self._build_bite_rows()
        self.restore_defaults()
        self.activity_timer = QTimer(self)
        self.activity_timer.setInterval(500)
        self.activity_timer.timeout.connect(self.refresh_activity)
        self.activity_timer.start()
        self.arinc_thread.start()
        self.rs_thread.start()

    def _build_bite_rows(self):
        table = self.ui.bite_table
        for code, name in enumerate(FAULT_WORDS.FAULT_NAMES):
            table.setItem(code, 0, QTableWidgetItem(f'{code:03d}'))
            table.setItem(code, 1, QTableWidgetItem(name))
            table.setItem(code, 2, QTableWidgetItem('—'))
        table.selectRow(0)

    def filter_bite(self, *_):
        term = self.ui.bite_search.text().strip().lower()
        mode = self.ui.bite_filter.currentText()
        for code, name in enumerate(FAULT_WORDS.FAULT_NAMES):
            active = bool(self.bite_matrix is not None and self.bite_matrix & (1 << code))
            matches = not term or term in f'{code:03d} {name}'.lower()
            if mode == 'Active':
                matches &= active
            elif mode == 'Clear':
                matches &= self.bite_matrix is not None and not active
            self.ui.bite_table.setRowHidden(code, not matches)

    @pyqtSlot(object)
    def show_bite_matrix(self, matrix):
        self.bite_matrix = matrix
        self.rs_last_rx_ms = self.clock.elapsed()
        self.refresh_activity()
        self.ui.bite_status.setText(f'{matrix.bit_count()} active fault(s) · current 14-byte matrix')
        for code in range(len(FAULT_WORDS.FAULT_NAMES)):
            active = bool(matrix & (1 << code))
            item = self.ui.bite_table.item(code, 2)
            item.setText('ACTIVE' if active else 'Clear')
            item.setForeground(QColor('#ad4b19' if active else '#27815a'))
        self.filter_bite()
        self.show_bite_detail(self.ui.bite_table.currentRow(), 0)

    @pyqtSlot(str)
    def show_bite_unavailable(self, reason):
        self.bite_matrix = None
        self.ui.bite_status.setText(f'Matrix unavailable: {reason}')
        for code in range(len(FAULT_WORDS.FAULT_NAMES)):
            self.ui.bite_table.item(code, 2).setText('—')
        self.filter_bite()
        self.show_bite_detail(self.ui.bite_table.currentRow(), 0)

    def show_bite_detail(self, row, _column, *_):
        if not 0 <= row < len(FAULT_WORDS.FAULT_NAMES):
            return
        self.ui.bite_detail_title.setText(f'{row:03d} · {fault_name(row)}')
        state = 'Current state unavailable' if self.bite_matrix is None else (
            'ACTIVE' if self.bite_matrix & (1 << row) else 'Clear')
        self.ui.bite_detail_state.setText(f'Matrix bit {row:03d}: {state}')
        word = next(name for name, first in FAULT_WORDS.WORD_START_CODES.items()
                    if first <= row < first + 16)
        self.ui.bite_detail_source.setText(
            f'{word} · bit {row - FAULT_WORDS.WORD_START_CODES[word]}\n'
            'CMM 21-33-21 · BIT Fault Matrix · 14 bytes')

    def refresh_disc_table(self, number, word):
        rows = DISC_INFO.decode_arinc_disc_info(number, word)
        self.ui.disc_hex[number].setText(
            f'ARINC word {word:08X}H · SSM {(word >> 29) & 3:02b}')
        table = self.ui.disc_tables[number]
        table.setRowCount(len(rows))
        for row, values in enumerate(rows):
            for col, value in enumerate(values):
                table.setItem(row, col, QTableWidgetItem(value))

    @pyqtSlot(str, object)
    def slot_output_word(self, label_octal, word):
        self.arinc_last_rx_ms = self.clock.elapsed()
        self.refresh_activity()
        if label_octal in ('057', '060'):
            number = 1 if label_octal == '057' else 2
            self.refresh_disc_table(number, word)
        elif label_octal in ('107', '127'):
            decoded = ArincWorker._decode_bnr(word, lsb_bit=13, resolution=1.0)
            self.ui.output_labels[label_octal].setText(f'{decoded["value"]:,.0f} ft · SSM {decoded["ssm"]:02b}')
        elif label_octal == '150':
            decoded = ArincWorker._decode_bnr(word, lsb_bit=14, resolution=0.25)
            self.ui.output_labels['150'].setText(f'≈ {decoded["value"]:.2f} SLFpm · SSM {decoded["ssm"]:02b}')
            self.ui.output_labels['150'].setToolTip(f'Пробная расшифровка · слово {word:08X}H')
        elif label_octal == '152':
            # Масштаб 2^-13 psi сопоставлен с показанием CAB PRESS на самом блоке.
            pressure = ArincWorker._decode_bnr(word, lsb_bit=11, resolution=1 / 8192)
            pressure_hpa = pressure['value'] * 68.9475729
            pressure_psi_display = math.trunc(pressure['value'] * 100) / 100
            self.ui.output_labels['152'].setText(
                f'{pressure_hpa:.2f} hPa · {pressure_psi_display:.2f} psi'
            )
            self.ui.output_labels['152'].setToolTip(
                f'{pressure["value"]:.3f} psi · ARINC word {word:08X}H · SSM {pressure["ssm"]:02b}'
            )
        elif label_octal == '270':
            self.ui.output_labels['270'].setText(f'{(word >> 10) & 0x7FFFF:05X}H · SSM {(word >> 29) & 3:02b}')

    @pyqtSlot(dict)
    def slot_bus_activity(self, active):
        if any(active.values()):
            self.arinc_last_rx_ms = self.clock.elapsed()
        self.refresh_activity()

    @pyqtSlot(tuple)
    def slot_ofv_reply(self, positions):
        self.rs_last_rx_ms = self.clock.elapsed()
        self.ui.output_labels['ofv'].setText(f'{positions[0]}° commanded')
        if self._waiting_for_first_p:
            self._waiting_for_first_p = False
            self.ofv_startup_timer.start()
        self.refresh_activity()

    def set_ofv_operational(self):
        self.ui.ofv_state.setCurrentIndex(1)
        self.send_ofv()

    def reset_ofv_startup(self):
        self.ofv_startup_timer.stop()
        self._waiting_for_first_p = True
        self.ui.ofv_state.setCurrentIndex(0)
        self.send_ofv()

    @pyqtSlot(bytes)
    def slot_rs_packet(self, _packet):
        now = self.clock.elapsed()
        if self.rs_last_rx_ms is None or now - self.rs_last_rx_ms >= 3000:
            self.clear_software_identity()
        self.rs_last_rx_ms = now
        if not self._software_identity_requested and not self.software_identity_timer.isActive():
            self.software_identity_timer.start()
        self.refresh_activity()

    def clear_software_identity(self):
        self.software_identity_timer.stop()
        self._software_identity_requested = False
        for value in self.ui.software_identity.values():
            value.setText('—')
            value.setToolTip('')

    def request_software_identity(self):
        if self.rs_last_rx_ms is None or self.clock.elapsed() - self.rs_last_rx_ms >= 3000:
            self.clear_software_identity()
            return
        self._software_identity_requested = True
        self.sig_read_software_identity.emit()

    @pyqtSlot(str, str, str)
    def show_software_identity(self, link, issue, crc):
        if not self._software_identity_requested:
            return
        for key, value in (('link', link), ('issue', issue), ('crc', crc)):
            self.ui.software_identity[key].setText(value)
            self.ui.software_identity[key].setToolTip('')

    @pyqtSlot(str)
    def show_software_identity_error(self, message):
        if not self._software_identity_requested:
            return
        for value in self.ui.software_identity.values():
            value.setText('—')
            value.setToolTip(f'Read failed: {message}')

    @pyqtSlot(str)
    def slot_rs_port_opened(self, name):
        self.reset_ofv_startup()
        if name == self._pending_rs_port:
            self._save_port('rs-422', name)
            self.rs_port_name = name
            self._pending_rs_port = None
            self.ui.port_message.setText(f'RS-422 port opened: {name}')
        self.ui.rs_connection.setText(f'●  RS-422  ·  {name}')
        self.ui.rs_connection.setStyleSheet('color: #8be0bb;')

    def refresh_activity(self):
        now = self.clock.elapsed()
        arinc_on = self.arinc_last_rx_ms is not None and now - self.arinc_last_rx_ms < 2000
        rs_on = self.rs_last_rx_ms is not None and now - self.rs_last_rx_ms < 3000
        if not rs_on and self.rs_last_rx_ms is not None:
            self.rs_last_rx_ms = None
            self.clear_software_identity()
            self.reset_ofv_startup()
        self.ui.arinc_activity.setText('●  ARINC 429  ·  RECEIVING' if arinc_on else '○  ARINC 429  ·  NO OUTPUT')
        self.ui.rs_activity.setText('●  RS-422  ·  ACTIVE' if rs_on else '○  RS-422  ·  NO RESPONSE')
        self.ui.arinc_activity.setStyleSheet(f'color: {"#16805d" if arinc_on else "#a45c25"};')
        self.ui.rs_activity.setStyleSheet(f'color: {"#16805d" if rs_on else "#a45c25"};')

    def restore_defaults(self):
        words = uut_encode.default_uut_in_words()
        table = self.ui.input_table
        previous = table.blockSignals(True)
        table.setRowCount(len(uut_encode.INPUT_FIELDS) + 1)
        for row, field in enumerate(uut_encode.INPUT_FIELDS):
            self._set_input_row(row, field.label, field.name,
                                f'{field.default:g}', field.unit, words[field.label])
            table.item(row, 2).setToolTip(
                f'{field.minimum:g} to {field.maximum:g} {field.unit}'
            )
        self._set_input_row(len(uut_encode.INPUT_FIELDS), '271', 'PNL_FLT',
                            '0000', 'HEX', words['271'])
        table.item(len(uut_encode.INPUT_FIELDS), 2).setToolTip('0000 to FFFF hexadecimal')
        table.blockSignals(previous)
        self.ui.panel_auto_selected.setChecked(True)
        self.ui.input_message.setText('Default ARINC inputs applied')
        self.ui.input_message.setStyleSheet('color: #16805d;')
        self.sig_change_uut_in_words.emit(words)
        self.ui.ofv_position.setText('110')
        self.ui.ofv_bite.setCurrentIndex(0)
        self.reset_ofv_startup()

    def _set_input_row(self, row, label, name, value, unit, word):
        for column, text in enumerate((label, name, value, unit, word)):
            item = QTableWidgetItem(text)
            if column != 2:
                item.setFlags(item.flags() & ~QtCore.Qt.ItemIsEditable)
            self.ui.input_table.setItem(row, column, item)

    def mark_inputs_pending(self, *_):
        self.ui.input_message.setText('Changes pending · press Apply ARINC inputs')
        self.ui.input_message.setStyleSheet('color: #a45c25;')

    def apply_inputs(self):
        table = self.ui.input_table
        words = {}
        normalized = {}
        for row, field in enumerate(uut_encode.INPUT_FIELDS):
            raw = table.item(row, 2).text().strip().replace(',', '.')
            try:
                value = float(raw)
                if not math.isfinite(value) or field.unit == 'ft' and not value.is_integer():
                    raise ValueError('enter a finite number; feet must be whole numbers')
                words[field.label] = field.encode(value)
                actual = ArincWorker._decode_bnr(
                    int(words[field.label], 16), field.lsb_bit, field.resolution
                )['value']
                normalized[field.label] = (
                    f'{actual:.0f}' if field.unit == 'ft' else
                    f'{actual:.4f}'.rstrip('0').rstrip('.')
                )
            except ValueError as exc:
                self.ui.input_message.setText(
                    f'{field.label}₈ · {field.name}: {exc} '
                    f'(allowed {field.minimum:g} to {field.maximum:g} {field.unit})'
                )
                self.ui.input_message.setStyleSheet('color: #b0443f;')
                table.setCurrentCell(row, 2)
                return

        panel_row = len(uut_encode.INPUT_FIELDS)
        raw_mask = table.item(panel_row, 2).text().strip().upper().removeprefix('0X').removesuffix('H')
        try:
            panel_mask = int(raw_mask, 16)
            words['271'] = uut_encode.encode_271(
                panel_mask, self.ui.panel_auto_selected.isChecked()
            )
        except ValueError:
            self.ui.input_message.setText('271₈ · PNL_FLT mask: enter 0000 to FFFF in HEX')
            self.ui.input_message.setStyleSheet('color: #b0443f;')
            table.setCurrentCell(panel_row, 2)
            return

        previous = table.blockSignals(True)
        for row, field in enumerate(uut_encode.INPUT_FIELDS):
            table.item(row, 2).setText(normalized[field.label])
            table.item(row, 4).setText(words[field.label])
        table.item(panel_row, 2).setText(f'{panel_mask:04X}')
        table.item(panel_row, 4).setText(words['271'])
        table.blockSignals(previous)
        self.sig_change_uut_in_words.emit(words)
        self.ui.input_message.setText('ARINC inputs applied')
        self.ui.input_message.setStyleSheet('color: #16805d;')

    def send_ofv(self):
        try:
            position = int(self.ui.ofv_position.text())
            if not -2 <= position <= 122:
                raise ValueError
        except ValueError:
            self.slot_handler_error('OFV position must be an integer from -2 to 122 degrees.')
            return
        self.sig_change_ofv.emit(bool(self.ui.ofv_state.currentIndex()),
                                 bool(self.ui.ofv_bite.currentIndex()), position)

    def _hex_input(self, widget, maximum, name):
        try:
            value = int(widget.text().strip(), 16)
            if not 0 <= value <= maximum:
                raise ValueError
            return value
        except ValueError:
            self.slot_handler_error(f'{name} must be hexadecimal in range 0000–{maximum:04X}.')
            return None

    def read_manual(self):
        address = self._hex_input(self.ui.read_address, 0xFFFF, 'Address')
        if address is not None:
            self.ui.read_reply.clear()
            self.sig_r_nvram.emit(self.ui.read_mode.currentIndex() == 0, address)

    def read_etc(self):
        self.ui.etc_value.clear()
        self.ui.etc_status.setText('Reading…')
        self.ui.read_etc.setEnabled(False)
        self.sig_read_etc.emit()

    @pyqtSlot(int, int, int)
    def show_etc(self, address, low, high):
        value = (high << 16) | low
        self.ui.etc_value.setText(f'{value:08X}H')
        self.ui.etc_value.setToolTip(f'Address {address:04X}H · LOW {low:04X}H · HIGH {high:04X}H')
        self.ui.etc_status.setText('NVM not initialized' if value == 0xFFFFFFFF else 'Read successfully')
        self.ui.read_etc.setEnabled(True)
        self.rs_last_rx_ms = self.clock.elapsed()

    @pyqtSlot(str)
    def show_etc_error(self, message):
        self.ui.etc_value.clear()
        self.ui.etc_value.setToolTip('')
        self.ui.etc_status.setText(f'Read failed: {message}')
        self.ui.read_etc.setEnabled(True)

    def write_manual(self):
        address = self._hex_input(self.ui.write_address, 0xFFFF, 'Address')
        byte = self.ui.write_mode.currentIndex() == 0
        data = self._hex_input(self.ui.write_data, 0xFF if byte else 0xFFFF, 'Data')
        if address is not None and data is not None:
            self.ui.write_reply.clear()
            self.sig_w_nvram.emit(byte, address, data)

    @pyqtSlot(int, str)
    def slot_rw_reply(self, write, reply):
        self.rs_last_rx_ms = self.clock.elapsed()
        (self.ui.write_reply if write else self.ui.read_reply).setText(reply)

    @pyqtSlot(int)
    def slot_read_progress(self, percent):
        self.ui.progress_bar.setValue(percent)
        count = min(RsWorker.FAULT_BUFFER_COUNT, round(percent * RsWorker.FAULT_BUFFER_COUNT / 100))
        self.ui.progress_label.setText(f'{count} / {RsWorker.FAULT_BUFFER_COUNT} buffers')
        self.ui.read_buffers.setEnabled(percent == 100 or percent == 0)

    @pyqtSlot(list)
    def show_fbuffs(self, buffers):
        self.fault_buffers = buffers
        self.flight_legs = relative_flight_legs(buffers)
        table = self.ui.buffer_table
        table.setRowCount(len(buffers))
        for row, buffer in enumerate(buffers):
            values = (row, f'{RsWorker.FAULT_MEMORY_START + row * FaultsBuffer.SIZE * 2:04X}H',
                      f'{buffer.fault_code:03d}', fault_name(buffer.fault_code),
                      self.flight_legs[row] if self.flight_legs[row] is not None else '—')
            for column, value in enumerate(values):
                table.setItem(row, column, QTableWidgetItem(str(value)))
        self.filter_buffers()
        if buffers:
            table.selectRow(0)

    def read_current_fb(self):
        self.ui.read_current_fb.setEnabled(False)
        self.ui.fb_pointer.setText('Чтение…')
        self.ui.fb_pointer_details.setText('—')
        self.ui.fb_status.setText('Чтение указателя и буфера…')
        self.sig_read_current_fb.emit()

    @pyqtSlot(int, int, int, int, str)
    def show_current_fb_pointer(self, table_base, entry_address, pointer_address,
                                buffer_address, details):
        self.ui.fb_pointer.setText(f'{buffer_address:04X}H')
        self.ui.fb_pointer_details.setText(
            f'2084H → {table_base:04X}H; '
            f'{entry_address:04X}H → {pointer_address:04X}H; '
            f'{pointer_address:04X}H → {buffer_address:04X}H'
            + (f'\n{details}' if details else ''))

    @pyqtSlot(int, object, list)
    def show_current_fb(self, address, buffer, raw):
        self.ui.read_current_fb.setEnabled(True)
        self.ui.fb_pointer.setText(f'{address:04X}H')
        self.ui.fb_status.setText(
            f'Запись по указателю · код {buffer.fault_code:03d} · {fault_name(buffer.fault_code)}')
        values = fault_buffer_row(0, buffer, None)
        table = self.ui.fb_fields
        table.setRowCount(len(FAULT_BUFFER_HEADERS) - 2)
        for row, (field, value) in enumerate(zip(FAULT_BUFFER_HEADERS[2:], values[2:])):
            table.setItem(row, 0, QTableWidgetItem(field))
            table.setItem(row, 1, QTableWidgetItem(str(value) if value is not None else '—'))
        self.ui.fb_raw.setText(' '.join(raw))

    @pyqtSlot(str)
    def show_current_fb_error(self, message):
        self.ui.read_current_fb.setEnabled(True)
        self.ui.fb_status.setText(f'Ошибка чтения: {message}')

    def filter_buffers(self, *_):
        term = self.ui.buffer_search.text().strip().lower()
        for row in range(self.ui.buffer_table.rowCount()):
            values = ' '.join(self.ui.buffer_table.item(row, col).text() for col in range(5))
            self.ui.buffer_table.setRowHidden(row, bool(term and term not in values.lower()))

    def show_buffer_detail(self, row, _column, *_):
        if not 0 <= row < len(self.fault_buffers):
            return
        buffer = self.fault_buffers[row]
        self.ui.buffer_summary.setText(
            f'Buffer {row} · {RsWorker.FAULT_MEMORY_START + row * FaultsBuffer.SIZE * 2:04X}H\n'
            f'Fault {buffer.fault_code:03d} · {fault_name(buffer.fault_code)}')
        values = fault_buffer_row(row, buffer, self.flight_legs[row])
        table = self.ui.buffer_fields
        table.setRowCount(len(values) - 2)
        for i, (field, value) in enumerate(zip(FAULT_BUFFER_HEADERS[2:], values[2:])):
            table.setItem(i, 0, QTableWidgetItem(field))
            table.setItem(i, 1, QTableWidgetItem(str(value)))

    def open_selected_record(self):
        self.open_buffer_record(self.ui.buffer_table.currentRow(), 0)

    def open_buffer_field(self, field_row, _column):
        buffer_index = self.ui.buffer_table.currentRow()
        if not 0 <= buffer_index < len(self.fault_buffers):
            return
        field = FAULT_BUFFER_HEADERS[field_row + 2]
        buffer = self.fault_buffers[buffer_index]
        if field in ('DISC_INFO1', 'DISC_INFO2'):
            number = int(field[-1])
            value = getattr(buffer, field.lower())
            decoded = DISC_INFO.make_disc_info_table(number, value)
        elif field in FAULT_WORDS.WORD_START_CODES:
            value = getattr(buffer, field.lower())
            decoded = FAULT_WORDS.make_fault_word_table(field, value)
        else:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(f'Buffer {buffer_index} · {field}')
        layout = QVBoxLayout(dialog)
        decoded.setParent(dialog)
        layout.addWidget(decoded)
        dialog.adjustSize()
        dialog.exec_()

    def open_buffer_record(self, row, _column):
        if not 0 <= row < len(self.fault_buffers):
            return
        buffer = self.fault_buffers[row]
        dialog = QDialog(self)
        dialog.setWindowTitle(f'Buffer {row} · full record')
        layout = QVBoxLayout(dialog)
        details = QPlainTextEdit()
        details.setReadOnly(True)
        lines = [f'{field}: {value}' for field, value in zip(
            FAULT_BUFFER_HEADERS, fault_buffer_row(row, buffer, self.flight_legs[row]))]
        for number in (1, 2):
            value = getattr(buffer, f'disc_info{number}')
            lines += ['', f'DISC_INFO{number}: {value:06X}H']
            lines += [f'  {bit:>5}  {name}: {setting}' for bit, name, setting in DISC_INFO.decode_disc_info(number, value)]
        for name in FAULT_WORDS.WORD_START_CODES:
            value = getattr(buffer, name.lower())
            lines += ['', f'{name}: {value:04X}H']
            lines += [f'  {bit:>5}  {fault}: {setting}' for bit, fault, setting in FAULT_WORDS.decode_fault_word(name, value)]
        raw = self.rs_handler.raw_buffs[row * FaultsBuffer.SIZE:(row + 1) * FaultsBuffer.SIZE]
        if len(raw) == FaultsBuffer.SIZE:
            lines += ['', 'RAW: ' + ' '.join(raw)]
        details.setPlainText('\n'.join(lines))
        layout.addWidget(details)
        dialog.resize(830, 650)
        dialog.exec_()

    def save_xlsx(self):
        expected = RsWorker.FAULT_BUFFER_COUNT * RsWorker.FAULT_BUFFER_SIZE
        if self.ui.progress_bar.value() != 100 or len(self.rs_handler.raw_buffs) != expected:
            self.slot_handler_error('Read all fault buffers before exporting.')
            return
        path, _ = QFileDialog.getSaveFileName(self, 'Export NVM',
                                              os.path.expanduser('~/moduleCPC_NVM.xlsx'),
                                              'Excel Files (*.xlsx)')
        if not path:
            return
        if not path.lower().endswith('.xlsx'):
            path += '.xlsx'
        try:
            build_nvm_workbook(self.rs_handler.raw_buffs).save(path)
        except Exception as exc:
            self.slot_handler_error(f'Could not export NVM: {exc}')

    def refresh_ports(self):
        available = {info.portName(): info.description() for info in QSerialPortInfo.availablePorts()}
        for selector, saved in ((self.ui.arinc_port_select, self.arinc_port_name),
                                (self.ui.rs_port_select, self.rs_port_name)):
            selected = selector.currentData() or saved
            selector.blockSignals(True)
            selector.clear()
            selector.addItem('Select port', '')
            for name in sorted(set(available) | ({saved} if saved else set())):
                description = available.get(name)
                title = f'{name} — {description}' if description else name
                if name not in available:
                    title += ' (not detected)'
                selector.addItem(title, name)
            index = selector.findData(selected)
            selector.setCurrentIndex(index if index >= 0 else 0)
            selector.blockSignals(False)
        self.ui.port_message.setText(f'{len(available)} port(s) available')

    def select_arinc_port(self, *_):
        name = self.ui.arinc_port_select.currentData()
        if not name:
            return
        self._requested_arinc_port = name
        self.ui.arinc_connection.setText(f'○  ARINC  ·  {name} · checking')
        self.ui.arinc_connection.setStyleSheet('color: #cbd8e9;')
        self.ui.port_message.setText(f'Checking ARINC adapter on {name}...')
        self.sig_connect_arinc_port.emit(name)

    def select_rs_port(self, *_):
        name = self.ui.rs_port_select.currentData()
        if not name:
            return
        self.clear_software_identity()
        self.rs_last_rx_ms = None
        self._pending_rs_port = name
        self.ui.port_message.setText(f'Opening RS-422 on {name}...')
        self.sig_connect_rs_port.emit(name)

    def _save_port(self, key, name):
        try:
            with open(self.ports_path, encoding='utf-8') as file:
                ports = json.load(file)
            ports[key] = name
            with open(self.ports_path, 'w', encoding='utf-8') as file:
                json.dump(ports, file, ensure_ascii=False, indent=2)
                file.write('\n')
        except (OSError, ValueError) as exc:
            self.slot_handler_error(f'Port opened, but settings could not be saved: {exc}')

    @pyqtSlot(str)
    def slot_arinc_port_verified(self, name):
        if name != self._requested_arinc_port:
            return
        self._save_port('arinc-com', name)
        self.arinc_port_name = name
        self.ui.arinc_connection.setText(f'●  ARINC  ·  {name}')
        self.ui.arinc_connection.setStyleSheet('color: #8be0bb;')
        self.ui.port_message.setText(f'ARINC connected: {name}')

    @pyqtSlot(str, str)
    def slot_arinc_port_failed(self, name, reason):
        if name != self._requested_arinc_port:
            return
        self.ui.arinc_connection.setText(f'○  ARINC  ·  {name} · offline')
        self.ui.arinc_connection.setStyleSheet('color: #cbd8e9;')
        self.ui.port_message.setText(f'ARINC {name}: {reason}')

    @pyqtSlot()
    def slot_rs_port_closed(self):
        self.clear_software_identity()
        self.rs_last_rx_ms = None
        self.reset_ofv_startup()
        self.ui.rs_connection.setText(f'○  RS-422  ·  {self.rs_port_name or "not set"} · offline')
        self.ui.rs_connection.setStyleSheet('color: #cbd8e9;')

    @pyqtSlot(str, str)
    def slot_rs_port_failed(self, name, reason):
        if name != self._pending_rs_port:
            return
        self._pending_rs_port = None
        self.ui.port_message.setText(f'RS-422 {name}: {reason}')
        selector = self.ui.rs_port_select
        selector.blockSignals(True)
        index = selector.findData(self.rs_port_name)
        selector.setCurrentIndex(index if index >= 0 else 0)
        selector.blockSignals(False)

    @pyqtSlot()
    def slot_arinc_connected(self):
        self.ui.port_message.setText('ARINC adapter verified')

    @pyqtSlot(str)
    def slot_handler_error(self, error):
        QMessageBox.critical(self, 'Error', error)

    def closeEvent(self, event):
        self.arinc_thread.quit()
        self.rs_thread.quit()
        self.arinc_thread.wait(2000)
        self.rs_thread.wait(2000)
        super().closeEvent(event)
