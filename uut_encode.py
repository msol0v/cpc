"""Кодирование входных ARINC 429 слов для CPC по CMM 21-33-21."""

from dataclasses import dataclass
from typing import Callable


def _reverse_label(label_octal: int) -> int:
    if not 0 <= label_octal <= 0xFF:
        raise ValueError('ARINC label must fit in 8 bits')
    result = 0
    for bit in range(8):
        result |= ((label_octal >> bit) & 1) << (7 - bit)
    return result


def _set_odd_parity(word: int) -> int:
    """Установить ARINC bit 32 так, чтобы в 32-битном слове было нечетное число единиц."""
    word &= 0x7FFFFFFF
    if word.bit_count() % 2 == 0:
        word |= 1 << 31
    return word


def _format_word(word: int) -> str:
    return f'{_set_odd_parity(word):08X}'


def encode_bnr(
    label_octal: int,
    value: float,
    *,
    resolution: float,
    lsb_bit: int,
    minimum: float,
    maximum: float,
    sdi: int = 0,
) -> str:
    """Закодировать BNR: magnitude в bits LSB..28, знак в bit 29, SSM=11."""
    if not minimum <= value <= maximum:
        raise ValueError(f'value {value} is outside range {minimum}..{maximum}')
    if not 0 <= sdi <= 3:
        raise ValueError('SDI must be in range 0..3')

    magnitude = round(abs(value) / resolution)
    magnitude_width = 29 - lsb_bit
    if magnitude >= 1 << magnitude_width:
        raise ValueError('value does not fit in the ARINC data field')

    word = _reverse_label(label_octal)
    word |= sdi << 8
    word |= magnitude << (lsb_bit - 1)
    word |= int(value < 0) << 28
    word |= 0b11 << 29  # BNR Normal Operation
    return _format_word(word)


def encode_203(palt_ft: float) -> str:
    return encode_bnr(0o203, palt_ft, resolution=1.0, lsb_bit=12,
                      minimum=-2000, maximum=50000)


def encode_204(cpalt1_ft: float) -> str:
    return encode_bnr(0o204, cpalt1_ft, resolution=1.0, lsb_bit=12,
                      minimum=-2000, maximum=50000)


def encode_220(cpalt2_ft: float) -> str:
    return encode_bnr(0o220, cpalt2_ft, resolution=1.0, lsb_bit=12,
                      minimum=-2000, maximum=50000)


def encode_206(cas_kts: float) -> str:
    return encode_bnr(0o206, cas_kts, resolution=0.0625, lsb_bit=15,
                      minimum=45, maximum=450)


def encode_344(n2_percent: float) -> str:
    return encode_bnr(0o344, n2_percent, resolution=0.015, lsb_bit=15,
                      minimum=0, maximum=123.2)


def encode_346(n1_percent: float) -> str:
    return encode_bnr(0o346, n1_percent, resolution=0.015, lsb_bit=15,
                      minimum=0, maximum=123.2)


def encode_107(scrfl_ft: float) -> str:
    return encode_bnr(0o107, scrfl_ft, resolution=1.0, lsb_bit=13,
                      minimum=-1000, maximum=42000)


def encode_127(slfe_ft: float) -> str:
    return encode_bnr(0o127, slfe_ft, resolution=1.0, lsb_bit=13,
                      minimum=-1000, maximum=14500)


def encode_271(panel_fault_bits: int = 0, auto_selected: bool = True, sdi: int = 0) -> str:
    """Закодировать PNL_FLT; fault bits занимают ARINC bits 11-26."""
    if not 0 <= panel_fault_bits <= 0xFFFF:
        raise ValueError('panel_fault_bits must fit in 16 bits')
    if not 0 <= sdi <= 3:
        raise ValueError('SDI must be in range 0..3')

    word = _reverse_label(0o271)
    word |= sdi << 8
    word |= panel_fault_bits << 10
    word |= int(auto_selected) << 26  # ARINC bit 27: PNL_ARINC_AUTO_FG
    # SSM=00: Normal Operation for a discrete word.
    return _format_word(word)


@dataclass(frozen=True)
class InputField:
    label: str
    name: str
    unit: str
    default: float
    encode: Callable[[float], str]
    lsb_bit: int
    resolution: float
    minimum: float
    maximum: float


INPUT_FIELDS = (
    InputField('203', 'PALT', 'ft', 8192, encode_203, 12, 1.0, -2000, 50000),
    InputField('204', 'CPALT1', 'ft', 7680, encode_204, 12, 1.0, -2000, 50000),
    InputField('220', 'CPALT2', 'ft', 7682, encode_220, 12, 1.0, -2000, 50000),
    InputField('206', 'CAS', 'kt', 50, encode_206, 15, 0.0625, 45, 450),
    InputField('346', 'N1', '% RPM', 21, encode_346, 15, 0.015, 0, 123.2),
    InputField('344', 'N2', '% RPM', 60, encode_344, 15, 0.015, 0, 123.2),
    InputField('107', 'SCRFL', 'ft', 35000, encode_107, 13, 1.0, -1000, 42000),
    InputField('127', 'SLFE', 'ft', 2000, encode_127, 13, 1.0, -1000, 14500),
)


def default_uut_in_words() -> dict[str, str]:
    """Набор Default Setup из CMM 21-33-21, страницы 1039-1040."""
    return {**{field.label: field.encode(field.default) for field in INPUT_FIELDS},
            '271': encode_271()}
