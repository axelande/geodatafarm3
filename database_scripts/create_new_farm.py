from typing import Self
import os
from qgis.PyQt.QtCore import QSettings
from qgis.PyQt.QtWidgets import QMessageBox
import datetime
import requests
import hashlib
import psycopg2
from psycopg2 import sql as pgsql
from ..support_scripts.__init__ import TR, isint
from ..core import farm_schema
from ..core.naming import derive_login
from ..support_scripts.notifier import report_success, report_warning, report_error
from ..support_scripts.notifier import log as gdf_log
from .db import DB
from . import login_guard
#from ..GeoDataFarm import GeoDataFarm
__author__ = 'Axel Horteborn'

# The web site's farm-creation endpoint (geodatafarm_web apps/farms/compat.py)
CREATE_FARM_URL = 'https://www.geodatafarm.com/create/'

# Domains that only exist as examples (RFC 2606): nobody reads mail there
EXAMPLE_DOMAINS = ('example.com', 'example.org', 'example.net')


def looks_made_up(email: str) -> bool:
    """True for an address typed only to get past the box: the dialog's own
    example and variants of it (your@email.com, your1@email.com), or an
    example domain. The welcome mail and a forgotten password are sent to
    this address, so the owner would never get them. The same rule is in
    geodatafarm_web apps/farms/log_digest.py."""
    local, _, domain = email.strip().lower().rpartition('@')
    return (not local or local.startswith('your') or domain in EXAMPLE_DOMAINS
            or domain.endswith(('.example', '.invalid', '.test')))


class CreateFarm:
    def __init__(self: Self, parent_widget, new_farm: bool) -> None:
        """Sends a request to create a database for the farm

        Parameters
        ----------
        parent_widget: GeoDataFarm
        new_farm: bool,
            True if the user creates new farm,
            False if user connects to a farm
        """
        self.qsettings: QSettings = QSettings()
        if new_farm:
            from ..widgets.create_farm_popup import CreateFarmPopup
            self.CF = CreateFarmPopup()
            self.CF.PBCreateDatabase.clicked.connect(self.create_new_farm)
        else:
            from ..widgets.connect_to_farm import ConnectFarmPopup
            self.CF = ConnectFarmPopup()
            self.CF.PBConnectExisting.clicked.connect(self.connect_to_source)
        self.parent_widget = parent_widget
        translate = TR('CreateFarm')
        self.tr = translate.tr
        self.plugin_dir = parent_widget.plugin_dir
        self.dock_widget = parent_widget.dock_widget
        self.db = None

    def run(self):
        """Presents the sub widget CreateFarm"""
        self.CF.show()
        self.CF.exec()

    def create_new_farm(self):
        """Sends a request to the server and asks it to create the database for
         the farm, when the database is created does the server return a
         message telling if the farm name or user name is taken else a message
         that the database has been created."""
        username_inp = self.CF.user_name.text()
        password_inp = self.CF.pass_word.text()
        farmname_inp = self.CF.farm_name.text()
        email_inp = self.CF.email_field.text()
        first_year = int(self.CF.DEFirstYear.text())
        if first_year > 2029:
            report_warning(self.tr(
                'The first year must be less than 2030'))
            return
        # the boxes only show "name"/"farmname" as grey hints now, so an
        # untouched box is empty (and [0] below would fail on it)
        if not username_inp.strip() or not farmname_inp.strip() or not password_inp:
            report_warning(self.tr('Fill in farm name, user name and password.'))
            return
        if '@' not in email_inp or ' ' in email_inp.strip():
            report_warning(self.tr(
                'The e-mail must be a real e-mail address'))
            return
        if username_inp == self.tr('name'):
            report_warning(self.tr(
                'The user name must be different from "name"'))
            return
        if isint(username_inp[0]):
            report_warning(self.tr(
                'The user name can not start with a number'))
            return
        if looks_made_up(email_inp):
            report_warning(self.tr(
                'The e-mail must be a real e-mail address'))
            return
        if farmname_inp == self.tr('farmname'):
            report_warning(self.tr(
                'The farm name must be different from "farmname"'))
            return
        if isint(farmname_inp[0]):
            report_warning(self.tr(
                'The farm name can not start with a number'))
            return
        username, password, farmname = self._derive_login(
            username_inp, password_inp, farmname_inp)
        insertion_ok = False
        try:
            # https and the values in the body (geodatafarm_web
            # apps/farms/compat.py reads both): plain http could be blocked
            # by antivirus/company networks and sent the password hash
            # unencrypted. www is the canonical host, so no redirect turns
            # the POST into a GET. The server creates the farm and sends
            # two mails before it answers, so allow it time (GitHub issue
            # 2026-12: "Is your computer online?" on a working connection).
            r = requests.post(
                CREATE_FARM_URL,
                data={'username': username, 'password': password,
                      'farmname': farmname, 'email': email_inp.strip()},
                timeout=(10, 90))
        except requests.exceptions.Timeout as exc:
            report_error(self.tr(
                'The server did not answer in time. Your farm may still have been '
                'created: wait a minute and try "Connect to farm" with the same '
                'names and password before creating it again.'), detail=str(exc))
            return
        except requests.exceptions.RequestException as exc:
            report_error(self.tr(
                '- Is your computer online? \n- If you are sure that please send an email to geodatafarm@gmail.com'),
                detail=str(exc))
            return
        if r.status_code == 400:
            report_warning(self.tr('The e-mail must be a real e-mail address'))
            return
        if r.status_code == 429:
            report_warning(self.tr(
                'Too many farms were created from your network recently, please try again later.'))
            return
        if r.status_code >= 500:
            report_error(self.tr(
                'The server could not create the farm. Please try again later or send an email to geodatafarm@gmail.com'))
            return
        r = r.text.split(',')
        if len(r) < 3:  # not the "<farm ok>, <user ok>, true" answer
            report_error(self.tr(
                'The server could not create the farm. Please try again later or send an email to geodatafarm@gmail.com'),
                detail=','.join(r)[:500])
            return
        if r[0] == 'false':
            report_warning(self.tr('Farm name already taken, please choose another name for your farm!'))
            return
        elif r[1] == ' false':
            report_warning(self.tr('User name already taken, please choose another name as user name!'))
            return
        else:
            insertion_ok = True
        if not self.parent_widget.test_mode:
            for key, value in zip(["username", "dbpass", "farmname"], [username, password, farmname]):
                self.qsettings.setValue(f"geodatafarm/{key}", value)
        self.parent_widget.dock_widget.LFarmName.setText(farmname + ' is set\nas your farm')
        self._connect_to_db()
        self.parent_widget.db = self.db
        self.create_spec_functions()
        self.add_schemas()
        self.add_tables(first_year)
        self.parent_widget.set_buttons()
        self.parent_widget.populate.db = self.db
        self.parent_widget.populate.update_table_list()
        self.parent_widget.populate.reload_fields()
        self.parent_widget.populate.reload_crops()
        if self.parent_widget.test_mode:
            return True
        if insertion_ok:
            report_success(self.tr('Database created'))
        self.CF.done(0)

    def connect_to_source(self: Self) -> None:
        """Connects the plugin to another database"""
        username_inp = self.CF.user_name.text()
        password_inp = self.CF.pass_word.text()
        farmname_inp = self.CF.farm_name.text()
        if not username_inp.strip() or not farmname_inp.strip() or not password_inp:
            # an empty box would cost one of the login tries for nothing
            report_warning(self.tr('Fill in farm name, user name and password.'))
            return
        username, password, farmname = self._login_names(
            username_inp, password_inp, farmname_inp)

        if not self._connect_to_db((username, password, farmname)):
            # set_conn said why (and how many tries are left); the dialog
            # stays open and the farm saved before is kept
            return
        if not self.parent_widget.test_mode:
            for key, value in zip(["username", "dbpass", "farmname"], [username, password, farmname]):
                self.qsettings.setValue(f"geodatafarm/{key}", value)
            self.parent_widget.dock_widget.LFarmName.setText(farmname +
                                                         ' is set\nas your farm')
        self._complete_half_created_farm()
        self.reset_db_connections()
        # This is important when no connection is active at startup
        self.parent_widget.set_buttons()
        # This is important when another connection is active at startup
        self.parent_widget.populate.update_table_list()
        self.parent_widget.populate.reload_fields()
        self.parent_widget.populate.reload_crops()
        self.CF.done(0)

    def _complete_half_created_farm(self: Self) -> bool:
        """Add the schemas and tables a farm lacks. "Create farm" makes them
        only after the server answers; when 3.6.0 gave up waiting (the
        server was slow), the farm existed without them and every action
        failed (21 such farms on 2026-12-21). Connecting to such a farm now
        finishes the job. Returns True when something was added."""
        rows = self.db.execute_and_return(
            "SELECT to_regclass('public.fields') IS NOT NULL")
        if isinstance(rows, (list, tuple)) and rows and rows[0][0]:
            return False
        gdf_log.log(f'Farm {self.db.dbname} has no tables yet - creating them')
        # one statement at a time and quietly: whatever already exists
        # (a set-up that stopped half way) simply fails and is kept
        for name in farm_schema.SCHEMAS:
            self.db.execute_sql(pgsql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(
                pgsql.Identifier(name)), return_failure=True)
        self.db.execute_sql(farm_schema.MAKEGRID_2D_SQL, return_failure=True)
        # last year: room for this and last season's crops (the connect
        # dialog has no first-year box; "Create farm" defaults to 2025)
        for sql in farm_schema.table_statements(datetime.date.today().year - 1):
            self.db.execute_sql(sql, return_failure=True)
        return True

    @staticmethod
    def _derive_login(username_inp: str, password_inp: str, farmname_inp: str,
                      legacy: bool = False) -> tuple:
        """The database user, password hash and database (farm) name the
        typed-in credentials map to - see core.naming. ``legacy`` gives the
        pre-2026-11 spelling (å/ä/ö -> "_") that older farms were created
        with."""
        return derive_login(username_inp, password_inp, farmname_inp, legacy=legacy)

    def _login_names(self: Self, username_inp: str, password_inp: str,
                     farmname_inp: str) -> tuple:
        """Like :meth:`_derive_login`, but for an existing farm: when the
        input contains letters whose spelling changed (å/ä/ö, accents),
        tries the current spelling first and falls back to the old one, so
        farms and passwords created before the change still connect."""
        current = self._derive_login(username_inp, password_inp, farmname_inp)
        legacy = self._derive_login(username_inp, password_inp, farmname_inp, legacy=True)
        if current == legacy or self.parent_widget.test_mode:
            return current
        for candidate in (current, legacy):
            if self._can_connect(*candidate):
                return candidate
        return current

    @staticmethod
    def _can_connect(username: str, password: str, farmname: str) -> bool:
        """A one-off connection attempt to the GeoDataFarm server (the same
        host database_scripts/db.py's DB uses). A wrong password counts
        towards the server's lock-out (login_guard)."""
        try:
            conn = psycopg2.connect(host='geodatafarm.com', dbname=farmname, user=username,
                                    password=password, sslmode='require', connect_timeout=10)
        except psycopg2.Error as exc:
            if login_guard.kind(exc) == login_guard.BAD_LOGIN:
                login_guard.record_failure(QSettings())
            return False
        conn.close()
        return True

    def reset_db_connections(self: Self) -> None:
        """Resets the database connection"""
        self.parent_widget.db = self.db
        try:
            self.parent_widget.add_field.db = self.db
            self.parent_widget.populate.db = self.db
        except AttributeError:
            pass

    def _connect_to_db(self: Self, login: tuple | None = None) -> bool:
        """Connect to the farm: ``login`` = (user, password hash, farm), or
        the ones saved in QSettings. False when it failed (already reported)."""
        if self.parent_widget.test_mode:
            self.db = DB(self.dock_widget, path=self.plugin_dir, dbname = 'pytest_farm', dbuser = 'pytest_user',
                         dbpass = hashlib.sha256('pytest_pass'.encode()).hexdigest(), test_mode=self.parent_widget.test_mode)
        elif login is not None:
            username, password, farmname = login
            self.db = DB(self.dock_widget, path=self.plugin_dir, dbname=farmname,
                         dbuser=username, dbpass=password)
        else:
            self.db = DB(self.dock_widget, path=self.plugin_dir, test_mode=self.parent_widget.test_mode,
                         dbname=None)
        return self.db.set_conn()

    def create_spec_functions(self):
        """Generates the function makegrid_2d in the users postgres
        database."""
        if self.db is None:
            self._connect_to_db()
        self.db.execute_sql(farm_schema.MAKEGRID_2D_SQL)

    def add_tables(self, first_year):
        """Add field, crops and manual tables to the database"""
        if self.db is None:
            self._connect_to_db()
        for sql in farm_schema.table_statements(first_year):
            self.db.execute_sql(sql)

    def add_schemas(self):
        """Adds schemas to the new database"""
        if self.db is None:
            self._connect_to_db()
        self.db.execute_sql(farm_schema.schemas_sql())
