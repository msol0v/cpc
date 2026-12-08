"""Сканирование выходных ARINC-меток блока в течение 50 секунд."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys

from PyQt5.QtCore import QCoreApplication, QTimer

from arinc_handler import ArincWorker, reverse_number
from uut_encode import default_uut_in_words


BASE_DIR = Path(__file__).resolve().parent


class ScanWorker(ArincWorker):
    def __init__(self, port_name: str):
        super().__init__(port_name)
        self.label_counts = Counter()

    def call_word_handler(self, label_int: int, word_int: int):
        # Считаем все метки, включая неизвестные основной программе.
        label_octal = f'{reverse_number(label_int):03o}'
        self.label_counts[label_octal] += 1


def saved_arinc_port() -> str:
    try:
        with (BASE_DIR / 'ports.json').open(encoding='utf-8') as file:
            return json.load(file).get('arinc-com', '')
    except (OSError, ValueError):
        return ''


def print_result(counts: Counter):
    print('\nМетка (8) | Количество')
    print('----------+-----------')
    for label in sorted(counts):
        print(f'{label:>9} | {counts[label]:>10}')
    print(f'Итого слов: {sum(counts.values())}; меток: {len(counts)}')


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', default=saved_arinc_port(),
                        help='Порт ARINC-адаптера; по умолчанию из ports.json')
    args = parser.parse_args(argv)
    if not args.port:
        parser.error('Укажите порт через --port или сохраните arinc-com в ports.json')

    os.chdir(BASE_DIR)
    app = QCoreApplication.instance() or QCoreApplication([])
    worker = ScanWorker(args.port)
    worker.slot_change_uut_word(default_uut_in_words())

    timer = QTimer()
    timer.setSingleShot(True)
    timer.setInterval(50_000)

    def finish():
        worker.stop()
        print_result(worker.label_counts)
        app.exit(0)

    def connected(port):
        print(f'Порт {port} подключён. Сканирование 50 секунд...')
        timer.start()

    def connection_failed(port, reason):
        print(f'Не удалось подключиться к {port}: {reason}', file=sys.stderr)
        worker.stop()
        app.exit(1)

    worker.sig_port_verified.connect(connected)
    worker.sig_port_failed.connect(connection_failed)
    timer.timeout.connect(finish)
    if not worker.slot_connect():
        return 1
    return app.exec_()


if __name__ == '__main__':
    raise SystemExit(main())
