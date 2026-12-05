"""How names typed by a user become Postgres names.

Every GeoDataFarm client - the QGIS plugin, the web site, the mobile API -
must turn a typed user name, password and farm name into exactly the same
role, password hash and database name, or the user can't log in. This is
the one implementation; do not copy it.
"""
import hashlib
import unicodedata
from string import ascii_letters
from string import digits as str_digits

# How letters outside a-z are spelled when an ASCII-only name is needed
# (lowercase keys - check_text lowercases its result anyway):
# * Swedish/German/Danish/Norwegian spell these out: "Hörtegården" ->
#   "hoertegaarden", not "h_rteg_rden".
# * Latin letters that are not just a base letter plus an accent, so
#   dropping the accent can't handle them (Polish ł, Icelandic ð/þ, French
#   œ, Turkish ı, Sámi ŋ, Croatian đ).
# * Cyrillic (Russian-style spelling, plus the Ukrainian letters) and Greek
#   (ELOT 743-style), so a field named in those scripts gets a readable,
#   distinct name instead of a row of underscores.
# Any other accented letter just loses its accent ("é" -> "e"); see
# _transliterate. Scripts not listed (e.g. Chinese, Arabic) still become "_".
_TRANSLITERATION = {
    'å': 'aa', 'ä': 'ae', 'ö': 'oe', 'ø': 'oe', 'æ': 'ae', 'ü': 'ue', 'ß': 'ss',
    'ł': 'l', 'đ': 'd', 'ð': 'd', 'þ': 'th', 'œ': 'oe', 'ı': 'i', 'ŋ': 'ng',
    # Cyrillic
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'ґ': 'g', 'д': 'd', 'е': 'e', 'ё': 'e',
    'є': 'ye', 'ж': 'zh', 'з': 'z', 'и': 'i', 'і': 'i', 'ї': 'yi', 'й': 'y',
    'к': 'k', 'л': 'l', 'м': 'm', 'н': 'n', 'о': 'o', 'п': 'p', 'р': 'r',
    'с': 's', 'т': 't', 'у': 'u', 'ф': 'f', 'х': 'kh', 'ц': 'ts', 'ч': 'ch',
    'ш': 'sh', 'щ': 'shch', 'ъ': '', 'ы': 'y', 'ь': '', 'э': 'e', 'ю': 'yu',
    'я': 'ya',
    # Greek
    'α': 'a', 'β': 'v', 'γ': 'g', 'δ': 'd', 'ε': 'e', 'ζ': 'z', 'η': 'i',
    'θ': 'th', 'ι': 'i', 'κ': 'k', 'λ': 'l', 'μ': 'm', 'ν': 'n', 'ξ': 'x',
    'ο': 'o', 'π': 'p', 'ρ': 'r', 'σ': 's', 'ς': 's', 'τ': 't', 'υ': 'y',
    'φ': 'f', 'χ': 'ch', 'ψ': 'ps', 'ω': 'o',
}


def _transliterate(text: str) -> str:
    out = []
    for letter in text:
        lower = letter.lower()
        if lower in _TRANSLITERATION:
            out.append(_TRANSLITERATION[lower])
            continue
        # Drop accents ("é" -> "e", Greek "ά" -> "α" -> "a"); keep the
        # original letter (-> "_" in check_text) when nothing ASCII is left.
        decomposed = unicodedata.normalize('NFKD', letter)
        spelled = ''
        for c in decomposed:
            if unicodedata.combining(c):
                continue
            if c in ascii_letters:
                spelled += c
            elif c.lower() in _TRANSLITERATION:
                spelled += _TRANSLITERATION[c.lower()]
            else:
                spelled = ''
                break
        out.append(spelled if spelled else letter)
    return ''.join(out)


def check_text(text: str, allow_first_digit: bool = False, legacy: bool = False) -> str:
    """Checks that the text only contains ascii letters and numbers

    Letters such as å/ä/ö are spelled out first (å -> aa, ä -> ae,
    ö -> oe, and accents dropped: é -> e) instead of becoming "_".

    Parameters
    ----------
    text: str
    allow_first_digit: bool
    legacy: bool
        True gives the spelling used before 2026-11 (every such letter
        became "_"). Only for finding things named back then - e.g. the
        login fallback (see login_candidates), whose database user/farm
        names were derived with the old spelling.

    Returns
    -------
    str
        A text string with only ascii letters and numbers but starting with a number
    """
    if not legacy:
        text = _transliterate(text)
    only_char = ''
    for i, letter in enumerate(text):
        if letter in ascii_letters:
            only_char += letter
        elif allow_first_digit and i == 0 and letter in str_digits:
            only_char += letter
        elif i > 0 and letter in str_digits:
            only_char += letter
        elif letter == '%':
            only_char += 'pct'
        elif letter == '1':
            only_char += 'one'
        elif letter == '/':
            only_char += '_per_'
        elif letter == ' ':
            only_char += '_'
        else:
            only_char += "_"
    return only_char.lower()


def password_hash(password: str, legacy: bool = False) -> str:
    """The Postgres password of a GeoDataFarm role: sha256 of the cleaned
    typed password, as hex."""
    return hashlib.sha256(check_text(password, legacy=legacy).encode('utf-8')).hexdigest()


def derive_login(username: str, password: str, farmname: str = '',
                 legacy: bool = False) -> tuple[str, str, str]:
    """``(role, password_hash, database)`` for typed-in credentials.
    ``legacy`` gives the pre-2026-11 spelling (å/ä/ö -> "_") that older
    users and farms were created with."""
    return (check_text(username, legacy=legacy), password_hash(password, legacy=legacy),
            check_text(farmname, legacy=legacy))


def login_candidates(username: str, password: str,
                     farmname: str = '') -> list[tuple[str, str, str]]:
    """The logins to try for an existing user, in order: the current
    spelling, then - only if it differs - the legacy one."""
    current = derive_login(username, password, farmname)
    legacy = derive_login(username, password, farmname, legacy=True)
    return [current] if legacy == current else [current, legacy]
