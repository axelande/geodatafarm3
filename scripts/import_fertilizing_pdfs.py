"""Standalone importer for Näsgård MANAGEMENT "Gödselplan" (fertilizing plan) PDFs.

Parses the per-field fertilizer application tables out of the yearly PDF reports
and inserts them into ``ferti.manual`` in the farm's GeoDataFarm database.

Because the field names printed in the PDF rarely match the field names stored
in the database exactly (missing "å"/spelling differences, merged/renamed
fields, abbreviations, ...), the import is a two-step, human-in-the-loop
process:

  1. ``map``    - scans the PDFs, collects the distinct field names used in
                  them, fuzzy-matches each one against the field names that
                  already exist in the database and writes/updates an editable
                  CSV mapping file. You MUST open that CSV and check/correct
                  the ``db_field`` column (set it to ``SKIP`` to exclude a
                  field) before importing.

  2. ``import`` - re-parses the PDFs, applies the confirmed mapping and inserts
                  one row per nutrient (N/P/K/Mg/S/Na) a fertilizer application
                  actually delivered into ``ferti.manual`` - see that table's
                  ``nutrient`` column. Defaults to a dry run (prints what would
                  be inserted); pass ``--commit`` to actually write to the
                  database.

This script does not depend on QGIS - it talks to the database with plain
psycopg2, so it can be run from any Python environment that has psycopg2 (and,
for PDF parsing, pdfplumber - ``pip install pdfplumber``) installed.

Examples
--------
    python scripts/import_fertilizing_pdfs.py map --pdf-dir example_iso_files
    # -> edit example_iso_files/field_mapping.csv
    python scripts/import_fertilizing_pdfs.py import --pdf-dir example_iso_files
    # -> review the dry-run output, then:
    python scripts/import_fertilizing_pdfs.py import --pdf-dir example_iso_files --commit
"""
import argparse
import csv
import difflib
import getpass
import glob
import hashlib
import os
import re
import sys
from collections import defaultdict
from string import ascii_letters
from string import digits as str_digits

try:
    import pdfplumber
except ImportError:
    sys.exit("pdfplumber is required to run this script: pip install pdfplumber")

import psycopg2

FIELD_HEADER_RE = re.compile(r'^(\d+)\s*([^\d].*?)\s+([\d.,]+)\s*Ha\b(.*)$')
DATE_RE = re.compile(r'^√?(\d{4}-\d{2}-\d{2})$')
RATE_TERMINAL_RE = re.compile(r'^-?\d+[.,]\d{2}[kt]$')
PREFIX_RE = re.compile(r'^\d{1,3}$')
SINGLE_VALUE_COLS = {'%', 'N', 'P', 'K', 'Mg', 'S', 'Na'}
# ferti.manual.nutrient's fixed choice list (see widgets/add_data_form.py's
# FIELD_CHOICES) - one ferti.manual row per nutrient an application actually
# delivered, rather than one row for the whole product.
NUTRIENT_KEYS = ('N', 'P', 'K', 'Mg', 'S', 'Na')


# --------------------------------------------------------------------------
# PDF parsing
# --------------------------------------------------------------------------

def group_rows(words, tol=2.0):
    """Groups pdfplumber words into visual rows based on their 'top' position."""
    rows = []
    cur = []
    cur_top = None
    for w in sorted(words, key=lambda w: (w['top'], w['x0'])):
        if cur_top is None or abs(w['top'] - cur_top) <= tol:
            cur.append(w)
            if cur_top is None:
                cur_top = w['top']
        else:
            rows.append(sorted(cur, key=lambda w: w['x0']))
            cur = [w]
            cur_top = w['top']
    if cur:
        rows.append(sorted(cur, key=lambda w: w['x0']))
    return rows


def find_header_columns(row_words):
    """If row_words is the 'Tidpunkt Gödsel Per ha Totalt % N P K Mg S Na Kr/ha'
    header row, returns [(column_name, x_center), ...] sorted left to right.
    """
    texts = {w['text'] for w in row_words}
    if 'Tidpunkt' not in texts or 'Gödsel' not in texts:
        return None
    by_text = defaultdict(list)
    for w in row_words:
        by_text[w['text']].append(w)
    cols = [
        ('Tidpunkt', (by_text['Tidpunkt'][0]['x0'] + by_text['Tidpunkt'][0]['x1']) / 2),
        ('Godsel', (by_text['Gödsel'][0]['x0'] + by_text['Gödsel'][0]['x1']) / 2),
    ]
    per_w = by_text.get('Per', [None])[0]
    ha_w = by_text.get('ha', [None])[0]
    if per_w and ha_w:
        cols.append(('rate', (per_w['x0'] + ha_w['x1']) / 2))
    for name in ('Totalt', '%', 'N', 'P', 'K', 'Mg', 'S', 'Na'):
        w0 = by_text.get(name, [None])[0]
        if w0:
            cols.append((name, (w0['x0'] + w0['x1']) / 2))
    krha_w = by_text.get('Kr/ha', [None])[0]
    if krha_w:
        cols.append(('Kr/ha', (krha_w['x0'] + krha_w['x1']) / 2))
    cols.sort(key=lambda c: c[1])
    return cols


def bucket_row(row_words, columns):
    """Assigns each word in a row to the nearest column (scanning left to
    right, never moving the column pointer backwards), then repairs columns
    that are only ever expected to hold a single value by spilling extra
    tokens into the next column. This correctly reassembles values that got
    split into multiple word-tokens by pdfplumber (thousands separators,
    a leading '-' on negative money values, ...).
    """
    names = [n for n, _ in columns]
    centers = [c for _, c in columns]
    buckets = {n: [] for n in names}
    ptr = 0
    for w in row_words:
        cx = (w['x0'] + w['x1']) / 2
        best_i, best_d = ptr, abs(cx - centers[ptr])
        for i in range(ptr, len(centers)):
            d = abs(cx - centers[i])
            if d < best_d:
                best_d, best_i = d, i
        ptr = best_i
        buckets[names[ptr]].append(w['text'])
    for i, name in enumerate(names):
        if name in SINGLE_VALUE_COLS and len(buckets[name]) > 1:
            extra, buckets[name] = buckets[name][1:], buckets[name][:1]
            if i + 1 < len(names):
                buckets[names[i + 1]] = extra + buckets[names[i + 1]]
    return buckets


def parse_pdf(path):
    """Parses one Gödselplan PDF.

    Returns (rows, warnings). Each row is a dict with keys: field_id,
    field_name, crop, date, product, rate_raw (e.g. '340,00k'), totalt_raw,
    pct_raw, N, P, K, Mg, S, Na, krha_raw.
    """
    results = []
    warnings = []
    with pdfplumber.open(path) as pdf:
        for page_no, page in enumerate(pdf.pages, start=1):
            rows = group_rows(page.extract_words())
            columns = None
            current_field = None
            for row_words in rows:
                flattened = ' '.join(w['text'] for w in row_words)
                hdr = find_header_columns(row_words)
                if hdr:
                    columns = hdr
                    continue
                m = FIELD_HEADER_RE.match(flattened)
                if m:
                    current_field = {
                        'id': m.group(1),
                        'name': m.group(2).strip(),
                        'ha': m.group(3),
                        'crop': m.group(4).strip(),
                    }
                    continue
                if columns is None:
                    continue  # page boilerplate above the table header
                first_word = row_words[0]['text']
                date_m = DATE_RE.match(first_word)
                if not date_m:
                    continue  # Förfrukt / Tilldelat / Differens / legend / footer line
                if current_field is None:
                    warnings.append(f'{path}: page {page_no}: data row before any field header: {flattened}')
                    continue
                remaining = row_words[1:]
                terminal_idx = next(
                    (i for i, w in enumerate(remaining) if RATE_TERMINAL_RE.fullmatch(w['text'])), None)
                if terminal_idx is None:
                    warnings.append(f'{path}: page {page_no}: could not find a rate value in row: {flattened}')
                    continue
                pos = terminal_idx
                while pos > 0 and PREFIX_RE.fullmatch(remaining[pos - 1]['text']):
                    pos -= 1
                product = ' '.join(t['text'] for t in remaining[:pos])
                product = re.sub(r'^!\s*', '', product).strip()
                rate_raw = ''.join(t['text'] for t in remaining[pos:terminal_idx + 1])
                rest_columns = [c for c in columns if c[0] not in ('Tidpunkt', 'Godsel', 'rate')]
                buckets = bucket_row(remaining[terminal_idx + 1:], rest_columns) if rest_columns else {}
                results.append({
                    'field_id': current_field['id'],
                    'field_name': current_field['name'],
                    'crop': current_field['crop'],
                    'date': date_m.group(1),
                    'product': product,
                    'rate_raw': rate_raw,
                    'totalt_raw': ''.join(buckets.get('Totalt', [])),
                    'pct_raw': ''.join(buckets.get('%', [])),
                    'N': ''.join(buckets.get('N', [])),
                    'P': ''.join(buckets.get('P', [])),
                    'K': ''.join(buckets.get('K', [])),
                    'Mg': ''.join(buckets.get('Mg', [])),
                    'S': ''.join(buckets.get('S', [])),
                    'Na': ''.join(buckets.get('Na', [])),
                    'krha_raw': ''.join(buckets.get('Kr/ha', [])),
                })
    return results, warnings


def parse_all_pdfs(pdf_dir):
    """Parses every 'Gödsling *.pdf' file in pdf_dir. Returns (rows, warnings)
    with a 'source_file' and 'year' key added to every row.
    """
    all_rows = []
    all_warnings = []
    for path in sorted(glob.glob(os.path.join(pdf_dir, 'Gödsling *.pdf'))):
        year_m = re.search(r'(\d{4})', os.path.basename(path))
        year = year_m.group(1) if year_m else '0000'
        rows, warnings = parse_pdf(path)
        for r in rows:
            r['source_file'] = os.path.basename(path)
            r['year'] = year
        all_rows.extend(rows)
        all_warnings.extend(warnings)
    return all_rows, all_warnings


def swedish_number(s):
    """'−1 080,00' (already de-spaced by bucket_row) -> -1080.00"""
    return float(s.replace(',', '.'))


def normalize_rate(rate_raw):
    """'340,00k' -> (340.0, 'k'); returns (value_in_kg_per_ha, unit)."""
    m = re.match(r'^(-?\d+,\d{2})([kt])$', rate_raw)
    if not m:
        return None, None
    value = float(m.group(1).replace(',', '.'))
    unit = m.group(2)
    value_kg = value * 1000 if unit == 't' else value
    return value_kg, unit


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------

def _sanitize_password_text(text):
    """Reimplements support_scripts.check_text() without importing qgis.

    GeoDataFarm never sends what you type straight to Postgres: it first runs
    it through check_text() (ascii letters/digits kept, everything else
    replaced, then lowercased) and only then SHA-256 hashes it - see
    connect_to_source() in database_scripts/create_new_farm.py. The Postgres
    role's real password is that hash, not what you typed.
    """
    only_char = ''
    for i, letter in enumerate(text):
        if letter in ascii_letters:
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
            only_char += '_'
    return only_char.lower()


def hash_password(plain_password):
    sanitized = _sanitize_password_text(plain_password)
    return hashlib.sha256(sanitized.encode('utf-8')).hexdigest()


def connect_db(args):
    dbname = args.dbname or os.environ.get('GEODATAFARM_DBNAME') or input('Farm database name: ')
    dbuser = args.dbuser or os.environ.get('GEODATAFARM_DBUSER') or input('Database username: ')
    dbpass_plain = args.dbpass or os.environ.get('GEODATAFARM_DBPASS') or getpass.getpass(
        'Database password (the same one you log into GeoDataFarm with): ')
    dbpass = hash_password(dbpass_plain)
    return psycopg2.connect(host=args.host, port=5432, dbname=dbname, user=dbuser, password=dbpass)


def ensure_nutrient_column(conn):
    """Mirrors database_scripts.db.ensure_ferti_nutrient_column for a plain
    psycopg2 connection - this script deliberately doesn't import qgis, so
    it can't reuse that function directly. Self-heals a ferti.manual that
    predates the nutrient column, same as every in-plugin caller does; this
    script is just another caller that touches ferti.manual's shape and was
    missing the same call."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_schema = 'ferti'"
            " AND table_name = 'manual' AND column_name = 'nutrient'")
        if cur.fetchone():
            return
        cur.execute(
            "ALTER TABLE ferti.manual ADD COLUMN IF NOT EXISTS nutrient text"
            " NOT NULL DEFAULT 'N'")
    conn.commit()


def get_db_field_names(conn):
    with conn.cursor() as cur:
        cur.execute('SELECT field_name FROM fields ORDER BY field_name')
        return [row[0] for row in cur.fetchall()]


def existing_ferti_row(conn, field, date_, variety, nutrient, rate):
    with conn.cursor() as cur:
        cur.execute(
            'SELECT 1 FROM ferti.manual WHERE field = %s AND date_ = %s'
            ' AND variety = %s AND nutrient = %s AND rate = %s LIMIT 1',
            (field, date_, variety, nutrient, rate))
        return cur.fetchone() is not None


# --------------------------------------------------------------------------
# map command
# --------------------------------------------------------------------------

def cmd_map(args):
    rows, warnings = parse_all_pdfs(args.pdf_dir)
    for w in warnings:
        print('WARN:', w)
    if not rows:
        sys.exit(f'No fertilizing rows found under {args.pdf_dir!r} - check --pdf-dir.')

    if args.fields_file:
        with open(args.fields_file, encoding='utf-8') as fh:
            db_fields = [line.strip() for line in fh if line.strip()]
    else:
        conn = connect_db(args)
        try:
            db_fields = get_db_field_names(conn)
        finally:
            conn.close()
    if not db_fields:
        sys.exit('No fields returned from the database - is this the right farm?')

    seen = {}
    for r in rows:
        entry = seen.setdefault(r['field_id'], {'name': r['field_name'], 'years': set()})
        entry['years'].add(r['year'])

    existing = {}
    if os.path.exists(args.mapping):
        with open(args.mapping, newline='', encoding='utf-8') as fh:
            for row in csv.DictReader(fh):
                existing[row['pdf_field_id']] = row.get('db_field', '').strip()

    out_rows = []
    unresolved = 0
    for field_id in sorted(seen, key=lambda x: int(x)):
        name = seen[field_id]['name']
        years = ';'.join(sorted(seen[field_id]['years']))
        match = difflib.get_close_matches(name, db_fields, n=1, cutoff=0.0)
        suggestion = match[0] if match else ''
        confidence = round(difflib.SequenceMatcher(None, name, suggestion).ratio(), 2) if suggestion else 0.0
        db_field = existing.get(field_id, suggestion)
        if confidence < 0.85 and field_id not in existing:
            unresolved += 1
        out_rows.append({
            'pdf_field_id': field_id,
            'pdf_field_name': name,
            'years_seen': years,
            'suggested_db_field': suggestion,
            'confidence': confidence,
            'db_field': db_field,
        })

    with open(args.mapping, 'w', newline='', encoding='utf-8') as fh:
        writer = csv.DictWriter(fh, fieldnames=[
            'pdf_field_id', 'pdf_field_name', 'years_seen', 'suggested_db_field', 'confidence', 'db_field'])
        writer.writeheader()
        writer.writerows(out_rows)

    print(f'Wrote {len(out_rows)} field mappings to {args.mapping}')
    print(f'{unresolved} of them have low match confidence (<0.85) and need manual review.')
    print("Open the CSV, fix the 'db_field' column for every row (use the exact field_name from"
          " your database, or 'SKIP' to drop a field), then run the 'import' command.")


# --------------------------------------------------------------------------
# import command
# --------------------------------------------------------------------------

def load_mapping(path):
    if not os.path.exists(path):
        sys.exit(f'{path} does not exist - run the "map" command first.')
    mapping = {}
    with open(path, newline='', encoding='utf-8') as fh:
        for row in csv.DictReader(fh):
            db_field = (row.get('db_field') or '').strip()
            mapping[row['pdf_field_id']] = db_field
    return mapping


def cmd_import(args):
    mapping = load_mapping(args.mapping)
    rows, warnings = parse_all_pdfs(args.pdf_dir)
    for w in warnings:
        print('WARN:', w)

    conn = connect_db(args)
    try:
        ensure_nutrient_column(conn)
        db_fields = set(get_db_field_names(conn))

        unmapped_ids = {r['field_id'] for r in rows} - set(mapping)
        if unmapped_ids:
            print(f'{len(unmapped_ids)} field id(s) from the PDFs are missing from {args.mapping}: '
                  f'{sorted(unmapped_ids)} - run "map" again. Skipping their rows for now.')

        bad_targets = {v for v in mapping.values() if v and v.upper() != 'SKIP' and v not in db_fields}
        if bad_targets:
            print(f"These db_field values in {args.mapping} don't match any field in the database "
                  f"(typo?), their rows will be skipped: {sorted(bad_targets)}")

        (inserted, skipped_dupe, skipped_unmapped, skipped_badrate,
         skipped_badtarget, skipped_no_nutrient) = 0, 0, 0, 0, 0, 0
        cur = conn.cursor()
        for r in rows:
            db_field = mapping.get(r['field_id'])
            if not db_field or db_field.upper() == 'SKIP':
                skipped_unmapped += 1
                continue
            if db_field not in db_fields:
                skipped_badtarget += 1
                continue
            product_rate_kg, unit = normalize_rate(r['rate_raw'])
            if product_rate_kg is None:
                print(f"WARN: unparsable rate {r['rate_raw']!r} for {r['field_name']} {r['date']}"
                      f" {r['product']} - skipping row")
                skipped_badrate += 1
                continue
            totalt_unit = 'kg' if unit == 'k' else 'ton'
            # Kept on every sibling nutrient row below, not just one - the
            # per-nutrient rate is what feeds crop_simulation.py, but the
            # product-level context (what was actually spread, how much in
            # total, what it cost) would otherwise only live on whichever
            # row happened to come first.
            other = (f"Product rate: {product_rate_kg:.2f} kg/ha; Totalt: {r['totalt_raw']} {totalt_unit}"
                     f"{'; Utnyttjande: ' + r['pct_raw'] if r['pct_raw'] else ''}"
                     f"; N:{r['N']} P:{r['P']} K:{r['K']} Mg:{r['Mg']} S:{r['S']} Na:{r['Na']} kg/ha"
                     f"; Kr/ha: {r['krha_raw']}; Källa: {r['source_file']}")
            variety = r['product']
            date_ = r['date']
            field = db_field
            # The plan's heading is "<crop> , <variety>" (e.g. "Höstraps , DK
            # Expansion"): the crop alone goes in crop, the variety first in
            # other - ferti.manual's variety column is the product.
            crop, _sep, crop_variety = r['crop'].partition(' , ')
            crop, crop_variety = crop.strip(), crop_variety.strip()
            if crop_variety:
                other = f"Sort: {crop_variety}; {other}"
            table_ = f"pdf_import_{r['year']}"

            any_nutrient = False
            for nutrient in NUTRIENT_KEYS:
                raw_value = r.get(nutrient) or ''
                try:
                    value = swedish_number(raw_value) if raw_value else 0.0
                except ValueError:
                    print(f"WARN: unparsable {nutrient} value {raw_value!r} for {r['field_name']}"
                          f" {r['date']} {r['product']} - skipping that nutrient")
                    continue
                if not value:
                    continue  # e.g. K:0 for a straight nitrogen product - nothing to record
                any_nutrient = True
                rate = f'{value:.2f}'

                if args.skip_existing and existing_ferti_row(conn, field, date_, variety, nutrient, rate):
                    skipped_dupe += 1
                    continue

                if args.commit:
                    cur.execute(
                        "INSERT INTO ferti.manual"
                        " (field, crop, date_, date_text, variety, nutrient, rate, other, table_)"
                        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                        (field, crop, date_, date_, variety, nutrient, rate, other, table_))
                else:
                    print(f"[dry-run] {field} | {date_} | {crop} | {variety} | {nutrient}: {rate} kg/ha | {other}")
                inserted += 1
            if not any_nutrient:
                skipped_no_nutrient += 1

        if args.commit:
            conn.commit()
        print(f"\n{'Inserted' if args.commit else 'Would insert'}: {inserted}")
        print(f'Skipped (already in ferti.manual): {skipped_dupe}')
        print(f'Skipped (no/blank/SKIP mapping): {skipped_unmapped}')
        print(f"Skipped (db_field not found in database): {skipped_badtarget}")
        print(f'Skipped (rate could not be parsed): {skipped_badrate}')
        print(f'Applications with no nonzero N/P/K/Mg/S/Na (nothing to insert): {skipped_no_nutrient}')
        if not args.commit:
            print('\nThis was a dry run - nothing was written. Re-run with --commit to insert these rows.')
    finally:
        conn.close()


# --------------------------------------------------------------------------

def build_arg_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)

    def add_db_args(p):
        p.add_argument('--host', default='geodatafarm.com')
        p.add_argument('--dbname')
        p.add_argument('--dbuser')
        p.add_argument('--dbpass')

    p_map = sub.add_parser('map', help='Extract field names from the PDFs and build/update the mapping CSV.')
    p_map.add_argument('--pdf-dir', default='example_iso_files')
    p_map.add_argument('--mapping', default=None, help='Defaults to <pdf-dir>/field_mapping.csv')
    p_map.add_argument('--fields-file', help='Optional plain text file with one DB field name per line, '
                                              'used instead of querying the database.')
    add_db_args(p_map)
    p_map.set_defaults(func=cmd_map)

    p_import = sub.add_parser('import', help='Parse the PDFs and insert rows into ferti.manual.')
    p_import.add_argument('--pdf-dir', default='example_iso_files')
    p_import.add_argument('--mapping', default=None, help='Defaults to <pdf-dir>/field_mapping.csv')
    p_import.add_argument('--commit', action='store_true', help='Actually write to the database (default: dry run).')
    p_import.add_argument('--skip-existing', dest='skip_existing', action='store_true', default=True,
                           help='Skip rows that already exist in ferti.manual (default: on).')
    p_import.add_argument('--no-skip-existing', dest='skip_existing', action='store_false')
    add_db_args(p_import)
    p_import.set_defaults(func=cmd_import)

    return parser


def main():
    args = build_arg_parser().parse_args()
    if args.mapping is None:
        args.mapping = os.path.join(args.pdf_dir, 'field_mapping.csv')
    args.func(args)


if __name__ == '__main__':
    main()
