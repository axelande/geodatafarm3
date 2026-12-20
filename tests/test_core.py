"""core/ - the QGIS-free package shared with the web site and the API.

No database here: the farm schema is checked by recording the SQL. The
same code runs against pytest_farm at the start of every suite
(tests/__init__.py, empty_farm -> add_tables/create_spec_functions)."""
import ast
import os
import hashlib
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from ..core import farm_schema
from ..core.naming import check_text, derive_login, login_candidates, password_hash
from .. import support_scripts
from . import FARM_SCHEMAS

CORE_DIR = Path(__file__).resolve().parent.parent / 'core'
FORBIDDEN = ('qgis', 'PyQt5', 'PyQt6', 'sip')


def _imported_modules(path: Path):
    for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            yield node.module


@pytest.mark.parametrize('path', sorted(CORE_DIR.rglob('*.py')), ids=lambda p: p.name)
def test_core_never_imports_qgis_or_qt(path):
    bad = [m for m in _imported_modules(path) if m.split('.')[0] in FORBIDDEN]
    assert not bad, f'{path.name} imports {bad} - core must run without QGIS'


def test_core_imports_as_geodatafarm_core_without_qgis():
    # How the web site and the API see it: a separate interpreter with
    # nothing from QGIS on the path.
    code = (
        'import importlib.util, sys\n'
        f'spec = importlib.util.spec_from_file_location("geodatafarm_core", r"{CORE_DIR / "__init__.py"}",'
        f' submodule_search_locations=[r"{CORE_DIR}"])\n'
        'mod = importlib.util.module_from_spec(spec); sys.modules["geodatafarm_core"] = mod\n'
        'spec.loader.exec_module(mod)\n'
        'from geodatafarm_core import naming, farm_schema\n'
        'assert naming.check_text("Hörtegården") == "hoertegaarden"\n'
        'assert not any(m.split(".")[0] in ("qgis", "PyQt5", "PyQt6") for m in sys.modules)\n'
    )
    # Not -I: OSGeo4W's python needs its PYTHONHOME. Dropping PYTHONPATH is
    # what takes QGIS off the path; -s skips user site-packages.
    env = {k: v for k, v in os.environ.items() if k != 'PYTHONPATH'}
    result = subprocess.run([sys.executable, '-s', '-c', code], capture_output=True,
                            text=True, encoding='utf-8', env=env, cwd=CORE_DIR.parent.parent)
    assert result.returncode == 0, result.stderr


def test_plugin_uses_the_core_check_text():
    assert support_scripts.check_text is check_text


def test_known_hashes():
    # Postgres passwords of existing roles depend on these exact values.
    assert password_hash('pytest_pass') == hashlib.sha256(b'pytest_pass').hexdigest()
    assert password_hash('Lösen ord') == hashlib.sha256(b'loesen_ord').hexdigest()
    assert password_hash('Lösen ord', legacy=True) == hashlib.sha256(b'l_sen_ord').hexdigest()


def test_derive_login_and_candidates():
    assert derive_login('Axel', 'pw', 'Hörtegården') == (
        'axel', hashlib.sha256(b'pw').hexdigest(), 'hoertegaarden')
    assert login_candidates('axel', 'pw') == [derive_login('axel', 'pw')]
    current, legacy = login_candidates('Åsa', 'pw')
    assert current[0] == 'aasa' and legacy[0] == '_sa'


def test_init_farm_runs_every_statement_in_order():
    executed = []
    farm_schema.init_farm(executed.append, 2024)
    assert executed[0] == farm_schema.MAKEGRID_2D_SQL
    assert executed[1] == farm_schema.schemas_sql()
    assert len(executed) == 2 + 1 + len(farm_schema.OTHER_TABLES_SQL)
    for schema in farm_schema.SCHEMAS:
        assert f'create schema {schema};' in executed[1]


def test_fields_table_has_one_column_per_year():
    sql = farm_schema.fields_table_sql(2024)
    assert '_2023 text' not in sql
    assert '_2024 text' in sql and f'_{farm_schema.LAST_YEAR} text' in sql
    assert sql.count(' text,') == farm_schema.LAST_YEAR - 2024 + 1 + 1  # + "years text,"


@pytest.mark.parametrize('bad', [2051, 'x', None, 1066.0])
def test_fields_table_rejects_bad_years(bad):
    with pytest.raises(ValueError):
        farm_schema.fields_table_sql(bad)


def test_core_installs_as_a_package():
    # core/pyproject.toml maps the folder to the name geodatafarm_core.
    data = tomllib.loads((CORE_DIR / 'pyproject.toml').read_text(encoding='utf-8'))
    assert data['tool']['setuptools']['package-dir'] == {'geodatafarm_core': '.'}


def test_suite_setup_uses_the_same_schemas():
    assert FARM_SCHEMAS == farm_schema.SCHEMAS


def test_isoxml_grid_rows_run_south_to_north_and_product_is_referenced():
    import io
    import struct
    import zipfile

    from ..core import isoxml

    grid = [[1, 2, 3], [4, 5, 6]]          # row 0 = south
    files = isoxml.taskdata_files(grid, 13.0, 55.0, 0.001, 0.0005, 3, 2, '0006',
                                  'N <&> "1"', {'id': 'PDT1', 'name': 'NPK'})
    assert struct.unpack('<6i', files['GRD00000.BIN']) == (1, 2, 3, 4, 5, 6)
    xml = files['TASKDATA.XML'].decode('utf-8')
    assert '<PDT A="PDT1" B="NPK"/>' in xml and 'C="PDT1"' in xml
    assert 'B="N &lt;&amp;&gt; &quot;1&quot;"' in xml
    assert 'E="3" F="2"' in xml and 'H="24"' in xml
    names = zipfile.ZipFile(io.BytesIO(isoxml.taskdata_zip(
        grid, 13.0, 55.0, 0.001, 0.0005, 3, 2, '0006', 'x'))).namelist()
    assert sorted(names) == ['TASKDATA/GRD00000.BIN', 'TASKDATA/TASKDATA.XML']


class _RecordingRunner:
    def __init__(self, rows=()):
        self.calls, self._rows = [], list(rows)

    def rows(self, sql, params=None):
        self.calls.append((sql, params))
        return self._rows

    def run(self, sql, params=None):
        self.calls.append((sql, params))


def test_core_storage_sql_is_plain_text_for_both_drivers():
    from ..core import journal_fields, weather_store

    db = _RecordingRunner()
    weather_store.store_daily_weather(db, 'f "1"', [
        {'date': '2025-05-01', 'precipitation_mm': 1.0, 'temp_mean_c': 10, 'et0_mm': 2}])
    journal_fields.ensure_tables(db)
    for sql, _params in db.calls:
        assert isinstance(sql, str)
    assert 'weather."weather_2025"' in db.calls[1][0]


def test_farm_country_falls_back_to_the_template_in_use():
    from ..core import journal_fields

    db = _RecordingRunner([('template:spray', 'se_2026')])
    assert journal_fields.farm_country(db) == 'SE'


def test_moved_modules_are_the_core_modules():
    """support_scripts/<name>.py is an alias of core/<name>.py (moved
    2026-12-04, shared with the web site): one copy, so private names and
    monkeypatching reach the code the plugin runs."""
    import importlib

    for name in ('crop_models', 'soil_pedotransfer', 'season_water_model',
                 'fertilizer_timing_model', 'license_client'):
        plugin = importlib.import_module(f'{__package__.rsplit(".", 1)[0]}.support_scripts.{name}')
        core = importlib.import_module(f'{__package__.rsplit(".", 1)[0]}.core.{name}')
        assert plugin is core, name


def test_fertility_index_and_teach_scan_live_in_core():
    """The fertility index and the "Teach your model" scan/fit moved to core
    on 2026-12-04 for the web site; the plugin names are the core objects."""
    import importlib

    pkg = __package__.rsplit(".", 1)[0]
    plugin = importlib.import_module(f'{pkg}.database_scripts.fertility_index')
    core = importlib.import_module(f'{pkg}.core.fertility_index')
    assert plugin is core
    core_sim = importlib.import_module(f'{pkg}.core.crop_simulation')
    assert hasattr(core_sim.CropSimulation, '_compute_teach_scan')
    assert core_sim._fit_crop_model.__module__ == core_sim.__name__


def test_fertility_sources_and_classes_from_a_fake_db():
    from ..core import fertility_index

    class FakeDB:
        def execute_and_return(self, sql, params=None, **_kw):
            if '.manual' in sql and 'harvest' in sql:
                return [('h2024',), ('gone',)]
            if 'GROUP BY table_name' in sql:
                return [('h2024', 'pos'), ('elsewhere', 'pos')]
            if 'SELECT EXISTS' in sql:
                return [(False,)]
            if 'information_schema.tables' in sql:
                return [('h2024',)]
            if 'information_schema.columns' in sql:
                return [('yield', 'real'), ('field_row_id', 'integer'),
                        ('crop', 'text'), ('pos', 'USER-DEFINED')]
            raise AssertionError(sql)

    assert fertility_index.numeric_sources(FakeDB(), 'harvest', 'f') == [
        ('harvest', 'h2024', 'yield')]
    index = fertility_index.combine_sources({'a': [1, 2, 3], 'b': [3, None, 1]})
    assert index == [50.0, 50.0, 50.0]
    assert fertility_index.classify_index(index, [25, 75]) == [2, 2, 2]


def test_licence_check_tolerates_a_clock_slightly_behind_the_server(monkeypatch):
    """last_validated is the database server's now(); a computer whose clock
    runs a few seconds behind must still trust a fresh check - but a stamp
    far in the future (the table is writable by the farm) is not trusted."""
    from datetime import datetime, timedelta, timezone

    from ..core import farm_license
    from ..core.license_client import LicenseError

    now = datetime(2026, 12, 4, 19, 0, tzinfo=timezone.utc)
    stamp = {'value': now + timedelta(seconds=1)}
    monkeypatch.setattr(farm_license, 'read', lambda db: {
        'license_key': 'K', 'instance_id': 'i', 'last_validated': stamp['value']})

    class _Offline:
        def validate(self, key, instance):
            raise LicenseError('offline')

    assert farm_license.check(object(), _Offline(), now=now) == (True, '')
    stamp['value'] = now + timedelta(days=30)
    assert farm_license.check(object(), _Offline(), now=now) == (False, '')


class _ArchiveDB:
    """A runner over an in-memory archived_fields table."""

    def __init__(self, exists=False):
        self.exists, self.names, self.created = exists, [], False

    def rows(self, sql, params=None):
        if 'to_regclass' in sql:
            return [('public.archived_fields' if self.exists else None,)]
        return [(n,) for n in self.names]

    def run(self, sql, params=None):
        if sql.startswith('CREATE TABLE'):
            self.exists = self.created = True
        elif sql.startswith('INSERT') and params[0] not in self.names:
            self.names.append(params[0])
        elif sql.startswith('DELETE'):
            self.names = [n for n in self.names if n != params[0]]
        elif sql.startswith('UPDATE'):
            self.names = [params[0] if n == params[1] else n for n in self.names]


def test_field_archive_reads_without_creating_the_table():
    from ..core import field_archive
    db = _ArchiveDB()
    assert field_archive.archived(db) == set() and not db.created
    field_archive.restore(db, 'North')                    # nothing to do, nothing created
    assert not db.created
    field_archive.archive(db, 'North', 'anna')
    field_archive.archive(db, 'North', 'anna')            # twice: still one row
    assert db.created and field_archive.archived(db) == {'North'}
    field_archive.rename(db, 'North', 'North 2')
    assert field_archive.archived(db) == {'North 2'}
    assert field_archive.active(['East', 'North 2', 'West'], {'North 2'}) == ['East', 'West']
    field_archive.restore(db, 'North 2')
    assert field_archive.archived(db) == set()


def test_crop_models_know_swedish_crop_names():
    from ..core import crop_models as cm
    assert cm.get_crop_model('Potatis mat') is cm.CROP_MODELS['potato']
    assert cm.get_crop_model('Höstvete, bröd') is cm.CROP_MODELS['wheat']
    assert cm.get_crop_model('Vårkorn, malt') is cm.CROP_MODELS['barley']
    assert cm.get_crop_model('Höstkorn') is cm.CROP_MODELS['barley']
    assert cm.get_crop_model('Råg') is cm.CROP_MODELS['rye']
    assert cm.get_crop_model('Havre') is cm.CROP_MODELS['oats']
    assert cm.get_crop_model('Sockerbetor') is cm.DEFAULT_CROP_MODEL


def test_isobus_log_values_land_in_their_own_columns_in_metric_units():
    """A Fendt combine's TLG (tests/test_data/TASKDATA): its 58 log values
    repeat DDIs (the work state of each section, the maker's own DFFE) and
    the terminal shows imperial units. Each record points at a value's DLV
    by its position in the TLG xml - read in DDI groups, the values landed
    under other names (moisture 0-599 %, a constant negative yield)."""
    from ..core.pyagriculture.agriculture import PyAgriculture, UNNAMED_PREFIX
    reader = PyAgriculture(str(Path(__file__).parent / 'test_data' / 'TASKDATA'))
    reader.gather_data('debug', ['TLG00001.xml'], [])
    df = reader.tasks[0]
    units = df.attrs['unit_map']
    assert not [c for c in df.columns if c.startswith(UNNAMED_PREFIX)]
    assert units['dry_yield'] == 'kg/ha' and units['fuel_consumption'] == 'l/h'
    assert units['ambient_temperature'] == '°C'
    assert 9 < df['moisture'].median() < 16                       # %
    assert 3000 < df['dry_yield'].median() < 6000                 # kg/ha
    assert 15 < df['ambient_temperature'].median() < 30           # °C, July
    assert not df.columns.duplicated().any()


def test_iso_table_name_keeps_the_year():
    """The date part used to lose its first digit: 2023 -> _023, 1970 ->
    one970 (seen in real farms' table names, server log 2026-12)."""
    from ..core.dataset_import import table_name
    assert table_name('Home field', 'Potatoes', '2023-08-17T18:44:14') \
        == 'home_field_potatoes_2023_08_17t18_44_14'
    assert table_name('F3', 'Potatoes', '1970-01-01') == 'f3_potatoes_1970_01_01'


@pytest.mark.parametrize('text, expected', [
    ('', True), (None, True), ('   ', True),
    ('--- Select field ---', True), ('-- Select base file --', True),
    ('-- Sélectionner un champ --', True), ('--- Selecionar cultura ---', True),
    ('Home field', False), ('Field -- north', False), ('-- north', False),
])
def test_is_placeholder(text, expected):
    """Translated placeholders got through as real field and crop names
    (server log 2026-10/11), so the check no longer compares texts."""
    assert support_scripts.is_placeholder(text) is expected
