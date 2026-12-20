import os
import re
import socket
import webbrowser
import time
from collections import Counter
from datetime import datetime, timedelta

from psycopg2 import sql as pgsql
import matplotlib as mpl
from matplotlib import pyplot as _plt
from matplotlib.figure import Figure
from matplotlib.backends.backend_qt5agg import (
    FigureCanvasQTAgg as FigureCanvas)
from matplotlib.patches import Polygon as MplPolygon
from matplotlib.collections import PatchCollection
from shapely import wkt as shapely_wkt
from qgis.PyQt.QtCore import QSettings, Qt
from qgis.PyQt.QtWidgets import (
    QCheckBox, QHBoxLayout, QPushButton, QTableWidgetItem, QWidget)
from qgis.core import QgsApplication, QgsTask

from dataclasses import dataclass
from dataclasses import replace as dataclasses_replace

from ..widgets.crop_simulation_page import CropSimulationPage
from ..widgets.crop_settings_dialog import CropSettingsDialog
from ..support_scripts.__init__ import check_text, db_rows, TR, isfloat
from ..support_scripts.notifier import report_warning, report_error, report_success
from ..support_scripts.__init__ import is_placeholder
from ..support_scripts.notifier import log as gdf_log
from ..support_scripts.license_client import LicenseClient, LicenseError
from ..support_scripts.__init__ import PluginRunner
try:
    from ..core import farm_license
except ImportError:  # imported as a top-level package (tests, tools)
    from core import farm_license
from ..support_scripts.open_meteo_client import OpenMeteoClient, OpenMeteoError
from ..support_scripts.fertilizer_timing_model import (
    ADVANCED_HORIZON_DAYS, DailyWeather, FertilizerEvent, analyse_events,
    summarize)
from ..support_scripts.season_water_model import (
    daily_trace_with_relative_yield, estimate_season)
from ..support_scripts import crop_model_settings
from ..support_scripts import crop_models
from ..support_scripts import field_grid
from .db import ensure_ferti_nutrient_column
from . import weather_store
try:
    from ..core import crop_simulation as _core_simulation
except ImportError:  # imported as a top-level package (tests, tools)
    from core import crop_simulation as _core_simulation
SimulationCore = _core_simulation.CropSimulation
# Moved to core/crop_simulation.py; the names stay importable from here.
_CLAY_COLUMN_PREFIXES = _core_simulation._CLAY_COLUMN_PREFIXES
_FERTI_RATE_KEYS = _core_simulation._FERTI_RATE_KEYS
_HUMUS_COLUMN_PREFIXES = _core_simulation._HUMUS_COLUMN_PREFIXES
_MIN_USABLE_YIELD_T_HA = _core_simulation._MIN_USABLE_YIELD_T_HA
_SimulationInputs = _core_simulation._SimulationInputs
_SimulationResult = _core_simulation._SimulationResult

__author__ = 'Axel Horteborn'

# This module never calls pyplot itself (_render_heatmap/_render_curve_
# chart below both use a bare Figure(), never plt.figure()/subplots()),
# but pyplot's *interactive mode* is process-wide global state - if
# anything else already loaded into this QGIS session imports pyplot and
# leaves interactive mode on (database_scripts/mean_analyse.py does, via
# plt.subplots()), a freshly created Figure/FigureCanvas can still end up
# auto-shown as its own top-level window instead of staying embedded,
# purely because interactive mode happened to be on when it was drawn -
# not something this module's own (pyplot-free) code controls otherwise.
# ioff() just flips that one global flag back off; it doesn't create or
# track a figure, so it doesn't reintroduce the leak pyplot.figure()/
# subplots() would.
_plt.ioff()

# Where the Pro license key/activation instance id *used to be* stored, per
# computer. The licence now lives in the farm's database (core/farm_license.py,
# one activation per farm for plugin and web alike); a key found here is
# moved there the first time the farm is opened (see _license_from_qsettings).
LICENSE_KEY_SETTING = "geodatafarm/pro_license_key"
LICENSE_INSTANCE_SETTING = "geodatafarm/pro_license_instance_id"
LICENSE_LAST_VALIDATED_SETTING = "geodatafarm/pro_license_last_validated"
LICENSE_OFFLINE_GRACE_SECONDS = 14 * 24 * 60 * 60
# Manual developer escape hatch - see is_licensed()'s docstring.
DEV_BYPASS_LICENSE_SETTING = "geodatafarm/dev_bypass_license"
# Environment variable that marks a developer machine, letting the flag above
# work outside test mode (i.e. in the real QGIS app).
DEV_ENV_VAR = "GEODATAFARM_DEV"
PRO_LICENSE_CHECKOUT_URL = "https://geodatafarm.lemonsqueezy.com/checkout/buy/d4ac5d92-d55b-4798-b764-8faff5493c69?media=0&logo=0&discount=0"

_RISK_COLORS = {'low': 'green', 'moderate': 'orange', 'high': 'red',
                'unknown': 'gray'}
_SELECT_CROP = '--- Select crop ---'
# Trailing item in CBCrop - picking it reveals page.CBCropOther (a plain
# QLineEdit) for typing a crop name that isn't otherwise listed, instead
# of making the combo box itself editable (which loses the dropdown
# arrow/list-only click behaviour and makes every entry, known or
# farm-logged, look the same - see widgets/crop_simulation_page.py).
_OTHER_CROP = 'Other (type below)…'

# (settings_dlg spin box attribute name, crop_models.CropModel field name)
# for every field the settings popup's "Crop model" section can save - see
# crop_model_settings.BIG_LEVER_FIELDS/CURVE_SHAPE_FIELDS, which this must
# stay in sync with (a mismatch would silently drop a field from saving).
# Centralised here rather than repeated per field at each of the four call
# sites that touch all of them (_load_settings_for_current_variety,
# _dialog_crop_model, _save_crop_settings, set_widget_connections).
_BIG_LEVER_SPIN_FIELDS = (
    ('SBPotentialYield', 'potential_yield_t_ha'),
    ('SBKyInitial', 'ky_initial'),
    ('SBKyDevelopment', 'ky_development'),
    ('SBKyMidSeason', 'ky_mid_season'),
    ('SBKyLateSeason', 'ky_late_season'),
    ('SBKyNitrogen', 'ky_nitrogen'),
    ('SBMinYieldNitrogen', 'min_relative_yield_nitrogen'),
    ('SBNDemand', 'season_n_demand_kg_ha'),
    ('SBKyPotassium', 'ky_potassium'),
    ('SBMinYieldPotassium', 'min_relative_yield_potassium'),
    ('SBKDemand', 'season_k_demand_kg_ha'),
    ('SBPDemand', 'season_p_demand_kg_ha'),
    ('SBMgDemand', 'season_mg_demand_kg_ha'),
    ('SBReferenceSpacing', 'reference_spacing_mm'),
    ('SBSpacingSensitivity', 'spacing_sensitivity'),
    ('SBHeatThreshold', 'heat_stress_threshold_c'),
    ('SBKyHeat', 'ky_heat'),
)
_CURVE_SHAPE_SPIN_FIELDS = (
    ('SBGddBase', 'gdd_base_c'),
    ('SBRootDepthMin', 'root_depth_min_cm'),
    ('SBRootDepthMax', 'root_depth_max_cm'),
    ('SBRootDepthFullGdd', 'root_depth_full_gdd'),
    ('SBKcIni', 'kc_ini'),
    ('SBKcMid', 'kc_mid'),
    ('SBKcEnd', 'kc_end'),
    ('SBKcIniEndGdd', 'kc_ini_end_gdd'),
    ('SBKcMidEndGdd', 'kc_mid_end_gdd'),
    ('SBKcLateStartGdd', 'kc_late_start_gdd'),
    ('SBSeasonEndGdd', 'season_end_gdd'),
    ('SBNUptakeMidpoint', 'n_uptake_midpoint_gdd'),
    ('SBNUptakeSteepness', 'n_uptake_steepness'),
    ('SBKUptakeMidpoint', 'k_uptake_midpoint_gdd'),
    ('SBKUptakeSteepness', 'k_uptake_steepness'),
)
_MODEL_SPIN_FIELDS = _BIG_LEVER_SPIN_FIELDS + _CURVE_SHAPE_SPIN_FIELDS



class _RunSimulationTask(QgsTask):
    """Runs :meth:`CropSimulation._compute_simulation` - the slow part of
    "Run simulation" (Open-Meteo fetch, per-application analysis, season
    balance, per-cell stress map) - on a background thread via QGIS's task
    manager, so the UI doesn't freeze while it works. See
    CropSimulation.run_simulation for what builds and launches this, and
    CropSimulation._on_simulation_task_finished for how the result gets
    applied afterward, back on the main thread (QgsTask.finished() is
    always called on the main thread, even though run() runs on a worker
    thread - that split is exactly why the compute/apply methods either
    side of this are kept so strictly separate).

    self.db (database_scripts/db.py's DB) is backed by a real
    psycopg2.pool.ThreadedConnectionPool(1, 20, ...) - every execute_sql/
    execute_and_return call borrows a connection with pool.getconn() and
    returns it with pool.putconn() around that one call, so this task's
    (many, sequential) DB calls on the worker thread and anything the main
    thread does concurrently each get their own real connection rather
    than racing on one shared connection or on each other. A single
    connection is set to ISOLATION_LEVEL_AUTOCOMMIT (see DB._connect), so
    there's no lingering open transaction left holding locks between
    calls either.
    """

    def __init__(self, description, controller, inputs):
        super().__init__(description, QgsTask.Flag.CanCancel)
        self._controller = controller
        self._inputs = inputs
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self._controller._compute_simulation(self._inputs, self)
        except Exception as e:  # noqa: BLE001 - reported to the user, see finished()
            self.error = e
            return False
        # _compute_cell_traces checks isCanceled() periodically and can
        # return an incomplete result rather than raising - treat that as
        # failure too, so finished() never renders a partial run as if it
        # were the real, complete result.
        return not self.isCanceled()

    def finished(self, success):
        self._controller._on_simulation_task_finished(self, success)


# ----------------------------------------------------------------------
# "Teach your model": farm-wide accuracy scan + per-crop parameter fitting
# ----------------------------------------------------------------------

_FALLBACK_SEASON_DAYS = _core_simulation._FALLBACK_SEASON_DAYS
_GRID_STEPS = _core_simulation._GRID_STEPS
TrainingExample = _core_simulation.TrainingExample
_linspace = _core_simulation._linspace
_training_sse = _core_simulation._training_sse
_fit_crop_model = _core_simulation._fit_crop_model


class _RunTeachScanTask(QgsTask):
    """Runs :meth:`CropSimulation._compute_teach_scan` - the slow farm-wide
    scan behind "Teach your model"'s "Scan farm" button - on a background
    thread, mirroring :class:`_RunSimulationTask` exactly (same run()/
    finished() split, same pooled-connection story - see that class's
    docstring)."""

    def __init__(self, description, controller, allow_multiyear_crops=False):
        super().__init__(description, QgsTask.Flag.CanCancel)
        self._controller = controller
        self._allow_multiyear_crops = allow_multiyear_crops
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self._controller._compute_teach_scan(
                self, allow_multiyear_crops=self._allow_multiyear_crops)
        except Exception as e:  # noqa: BLE001 - reported to the user, see finished()
            self.error = e
            return False
        return not self.isCanceled()

    def finished(self, success):
        self._controller._on_teach_scan_finished(self, success)


class CropSimulation(SimulationCore):
    """Controller for the "Crop simulation" main tab (Pro feature) - see
    widgets/crop_simulation_page.py for the page this fills in and reacts
    to.

    Field-wide inputs (weather, the per-application fertilizer-timing
    detail, the season yield/irrigation estimate) work exactly like the
    fertilizer-timing analysis this replaces. What's new is the date-slider
    stress map: the field is split into a grid (support_scripts/
    field_grid.py - 2m cells, coarsened automatically only if that would be
    an unreasonable number of cells) and a day-by-day soil water balance
    (support_scripts/season_water_model.py's ``daily_trace_with_relative_yield``) runs once per
    cell, using that cell's own crop/soil/irrigation where imported/logged
    data covers it (falling back to the field-wide reading for
    crop/soil - not for irrigation, where "nothing logged" genuinely means
    zero - see :meth:`_resolve_crop_by_cell`/:meth:`_resolve_soil_by_cell`/
    :meth:`_resolve_irrigation_by_cell`). Only weather is shared field-wide
    outright: it doesn't vary meaningfully within one field, so it's
    fetched once for the whole run (see :meth:`_load_weather`).
    """

    def __init__(self, parent):
        self.parent = parent
        translate = TR('CropSimulation')
        SimulationCore.__init__(self, parent.db, PluginRunner(parent.db),
                                weather_client=OpenMeteoClient(), translate=translate.tr,
                                log=gdf_log.log)
        self.qsettings = QSettings()
        self.license_client = LicenseClient()
        self.page = CropSimulationPage()
        self.settings_dlg = CropSettingsDialog()
        # The license section lives directly on this page now (moved off
        # "Farm & Fields", since this is the feature it gates) - kept as a
        # separate name so it reads the same as the section it replaced.
        self.license_dlg = self.page
        self.canvas = None
        self.connect_buttons = False
        # Fertilizer applications added via "Add" in the page - used for
        # this run only, never written to the database.
        self._planned_events = []
        # Populated by run_simulation() for the date slider/heatmap.
        self._cell_polygons = {}   # cell_id -> polygon WKT
        self._cell_traces = {}     # cell_id -> {date_str: DailyStress}
        self._cell_varieties = {}  # cell_id -> variety name (only cells with one)
        self._trace_dates = []     # sorted date strings covered by the run
        self._cell_water_totals = {}  # cell_id -> {date_str: cumulative rain+irrigation mm}
        self._cell_yields = {}  # cell_id -> predicted yield t/ha at season end
        self._cell_yields_by_date = {}  # cell_id -> {date_str: predicted yield t/ha}
        # Cached inputs from the last successful run_simulation(), so the
        # Crop model settings popup can recompute a live preview without a
        # fresh Open-Meteo/DB round trip - see open_crop_settings and
        # _recompute_settings_preview.
        self._last_run = None
        # The crop/variety the settings popup is currently open for - see
        # _populate_settings_dialog/_load_settings_for_current_variety.
        # '' (not None) for _settings_variety means "crop-level, no variety".
        self._settings_crop_name = None
        self._settings_variety = ''
        # Spin-box values as of the last _load_settings_for_current_variety
        # call - see _save_crop_settings, which only saves a field whose
        # value has since diverged from this baseline.
        self._settings_starting_values = {}
        # The in-flight _RunSimulationTask or _RunTeachScanTask, if either
        # is currently working in the background - None otherwise. Shared
        # between both (not one flag per tab) since they'd otherwise race
        # on the same single shared self.db connection - see
        # _RunSimulationTask's docstring.
        self._running_task = None
        # Populated by run_teach_scan() - see _apply_teach_scan_result/
        # TrainingExample. _teach_fits is {crop_key: (crop_display,
        # fitted_model)}, filled in by _train_selected and read by
        # _save_teach_fit - both keyed the same way (crop_model_settings'
        # own case-insensitive normalisation) so a save always lands on
        # the crop it was actually fitted from.
        self._teach_examples = []
        self._teach_fits = {}
        self._teach_skip_reasons = None
        # Which column TWTeachExamples is currently sorted by (None until
        # the user clicks a header) and whether that sort is reversed -
        # see _sort_teach_examples for why this is a from-scratch rebuild
        # rather than QTableWidget's own setSortingEnabled.
        self._teach_sort_column = None
        self._teach_sort_reverse = False

    def set_widget_connections(self):
        """Wires the page's buttons - called once at startup (see
        GeoDataFarm.set_buttons), since this is a persistent tab rather
        than a dialog that gets freshly opened each time."""
        if self.connect_buttons:
            return
        self.page.PBActivateLicense.clicked.connect(self.activate_license)
        self.page.PBGetLicense.clicked.connect(
            lambda: webbrowser.open(PRO_LICENSE_CHECKOUT_URL))
        self.page.PBRun.clicked.connect(self.run_simulation)
        self.page.PBAddPlanned.clicked.connect(self.add_planned_event)
        self.page.PBRemovePlanned.clicked.connect(self.remove_planned_event)
        self.page.SLDate.valueChanged.connect(self._on_slider_changed)
        self.page.CBMapMode.currentIndexChanged.connect(self._change_map_mode)
        self._update_map_legend()
        self.page.PBCheckData.clicked.connect(self._check_field_year_data)
        self.page.PBScanFarm.clicked.connect(self.run_teach_scan)
        self.page.TWTeachExamples.horizontalHeader().sectionClicked.connect(
            self._sort_teach_examples)
        self.page.PBTrainSelected.clicked.connect(self._train_selected)
        self.page.PBTeachSaveCrop.clicked.connect(self._save_teach_fit)
        self.page.CBCrop.currentIndexChanged.connect(self._toggle_crop_other_field)
        self.page.PBCropSettings.clicked.connect(self.open_crop_settings)
        self.settings_dlg.PBSaveSettings.clicked.connect(self._save_crop_settings)
        self.settings_dlg.PBResetSettings.clicked.connect(self._reset_crop_settings)
        self.settings_dlg.CBVariety.currentIndexChanged.connect(
            self._load_settings_for_current_variety)
        for attr, _field in _MODEL_SPIN_FIELDS:
            getattr(self.settings_dlg, attr).valueChanged.connect(
                self._recompute_settings_preview)
        for spin_box in (self.settings_dlg.SBClay, self.settings_dlg.SBOrganicMatter,
                        self.settings_dlg.SBSpacing):
            spin_box.valueChanged.connect(self._recompute_settings_preview)
        self._refresh_license_status()
        self._populate_crop_combo()
        self.connect_buttons = True

    # ------------------------------------------------------------------
    # Licensing
    # ------------------------------------------------------------------

    def _license_db(self):
        return PluginRunner(self.parent.db)

    def _farm_name(self):
        return getattr(self.parent.db, 'dbname', '') or ''

    def _license_from_qsettings(self):
        """Moves a key activated on this computer (the plugin's old,
        per-machine storage) into the open farm's database, once, and
        forgets it here - so it licenses that farm everywhere instead of
        every farm opened on this machine."""
        key = self.qsettings.value(LICENSE_KEY_SETTING, '') or ''
        instance_id = self.qsettings.value(LICENSE_INSTANCE_SETTING, '') or ''
        if not key or not instance_id:
            return
        db = self._license_db()
        if farm_license.read(db) is None:
            farm_license.store(db, key, instance_id, socket.gethostname(),
                               'QGIS ' + socket.gethostname(), validated=False)
        for setting in (LICENSE_KEY_SETTING, LICENSE_INSTANCE_SETTING,
                        LICENSE_LAST_VALIDATED_SETTING):
            self.qsettings.remove(setting)

    def activate_license(self):
        """Activates the license key typed into the page - for the farm, so
        one activation covers every computer and the web site."""
        key = self.license_dlg.LELicenseKey.text().strip()
        if not key:
            report_warning(self.tr('Please enter a license key.'))
            return
        try:
            ok, error = farm_license.activate(
                self._license_db(), self.license_client, key, self._farm_name(),
                'QGIS ' + socket.gethostname())
        except LicenseError as e:
            report_error(str(e))
            return
        if not ok:
            self.license_dlg.LLicenseStatus.setText(self.tr(
                'Not licensed: {error}').format(
                    error=error or self.tr('invalid license key.')))
            return
        self.license_dlg.LLicenseStatus.setText(self.tr(
            'Licensed. The crop simulation is unlocked.'))
        report_success(self.tr('GeoDataFarm Pro license activated.'))

    def _refresh_license_status(self):
        """Updates the status label from what's already saved, without a
        network round trip (used at startup so the tab is instant;
        :meth:`is_licensed` does the real, live check before running)."""
        try:
            self._license_from_qsettings()
            current = farm_license.read(self._license_db())
        except Exception as e:  # the tab must open even if the farm can't be read
            gdf_log.info(f'Pro license not read: {e}')
            current = None
        self.license_dlg.LELicenseKey.setText(current['license_key'] if current else '')
        if current:
            self.license_dlg.LLicenseStatus.setText(self.tr(
                'Licensed. The crop simulation is unlocked.'))
        else:
            self.license_dlg.LLicenseStatus.setText(self.tr(
                'Not licensed. Click "Get a Pro license" to purchase one, '
                'then paste the key you receive by email above and press '
                'Activate to unlock the crop simulation.'))

    def is_licensed(self):
        """Live-validates the saved license key/instance with Lemon Squeezy.

        Returns
        -------
        bool
            True if licensed. A previously validated license gets a bounded
            offline grace period for network errors; rejected server responses
            always fail closed.

            The ``geodatafarm/dev_bypass_license`` QSettings flag can skip the
            live check, but only in test mode or when the environment variable
            ``GEODATAFARM_DEV=1`` is set before QGIS starts (a developer's own
            machine). Without one of those it is ignored, so the flag alone
            never unlocks a user's installation.

                from qgis.PyQt.QtCore import QSettings
                QSettings().setValue('geodatafarm/dev_bypass_license', True)

            Set it back to False (or remove it) to test the real gate again.
        """
        dev_machine = (getattr(self.parent, 'test_mode', False)
                       or os.environ.get(DEV_ENV_VAR) == '1')
        if (dev_machine
            and self.qsettings.value(DEV_BYPASS_LICENSE_SETTING, False, type=bool)):
            return True
        self._license_from_qsettings()
        db = self._license_db()
        if farm_license.read(db) is None:
            return False
        licensed, error = farm_license.check(db, self.license_client)
        if not licensed and error:
            # The startup label only checks that a key is saved, so without
            # this an expired/refunded key kept reading "Licensed" while
            # every run was refused with no reason given.
            self.license_dlg.LLicenseStatus.setText(self.tr(
                'Not licensed: {error}').format(error=error))
        return licensed

    def _populate_crop_combo(self):
        """Fills "Use crop" with the crops this model has a literature-
        tuned profile for (see support_scripts/crop_models.CROP_MODELS)
        first, a separator, then whatever else this farm has used (the
        ``crops`` table) that isn't already one of those, and finally
        :data:`_OTHER_CROP` - picking that reveals page.CBCropOther (see
        :meth:`_toggle_crop_other_field`) for typing any other name, which
        still works fine, just without a crop-specific profile behind it
        (crop_models.get_crop_model falls back to a generic default for
        an unrecognised name)."""
        self.page.CBCrop.clear()
        self.page.CBCrop.addItem(self.tr(_SELECT_CROP))
        known = sorted(crop_models.CROP_MODELS.keys())
        for crop_name in known:
            self.page.CBCrop.addItem(crop_name.capitalize())
        known_set = set(known)
        rows = db_rows(self.db.execute_and_return(
            "SELECT crop_name FROM crops ORDER BY crop_name"))
        farm_crops = [crop_name for (crop_name,) in rows
                     if crop_name and crop_name.strip().lower() not in known_set]
        if farm_crops:
            self.page.CBCrop.insertSeparator(self.page.CBCrop.count())
            for crop_name in farm_crops:
                self.page.CBCrop.addItem(crop_name)
        self.page.CBCrop.insertSeparator(self.page.CBCrop.count())
        self.page.CBCrop.addItem(self.tr(_OTHER_CROP))
        self.page.CBCropOther.clear()
        self.page.CBCropOther.setVisible(False)

    def _toggle_crop_other_field(self):
        self.page.CBCropOther.setVisible(
            self.page.CBCrop.currentText() == self.tr(_OTHER_CROP))

    def _current_crop_override(self):
        """The crop name "Use crop" is currently set to, or ``''`` if
        it's on the "not set" sentinel - :data:`_OTHER_CROP`'s own typed-in
        text from page.CBCropOther if that's what's selected, otherwise
        the combo box's own current text. Centralised here since every
        caller that used to read page.CBCrop.currentText() directly needs
        to go through this now (see :meth:`_toggle_crop_other_field`)."""
        current = self.page.CBCrop.currentText().strip()
        if current == self.tr(_SELECT_CROP):
            return ''
        if current == self.tr(_OTHER_CROP):
            return self.page.CBCropOther.text().strip()
        return current

    def add_planned_event(self):
        """Adds a fertilizer application typed into the page to this run's
        analysis only - never written to the database. One application can
        carry several nutrients at once (a real compound product, e.g. an
        NPK+Mg blend, delivers them together) - N is the only one that
        affects which per-application timing-risk tier this event can use
        (see fertilizer_timing_model.analyse_events), P/K/Mg are otherwise
        independent and any subset of the four may be left blank."""
        rate_text = self.page.LEPlannedRate.text().strip()
        rate_text_p = self.page.LEPlannedRateP.text().strip()
        rate_text_k = self.page.LEPlannedRateK.text().strip()
        rate_text_mg = self.page.LEPlannedRateMg.text().strip()
        if not (rate_text or rate_text_p or rate_text_k or rate_text_mg):
            report_warning(self.tr(
                'Enter at least one nutrient rate for the planned application first.'))
            return
        date_str = self.page.DEPlannedDate.date().toString('yyyy-MM-dd')
        crop = self._current_crop_override()
        event = FertilizerEvent(
            date=date_str, rate_text=rate_text, crop=crop, rate_text_p=rate_text_p,
            rate_text_k=rate_text_k, rate_text_mg=rate_text_mg)
        self._planned_events.append(event)
        summary_parts = []
        notes = ''
        if rate_text:
            summary_parts.append('N: {}'.format(rate_text))
            notes += self._rate_parse_note('N', event.rate_kg_n_ha,
                self.tr(' - won\'t count toward the nitrogen balance, and '
                        'can\'t use the advanced timing model'))
        if rate_text_p:
            summary_parts.append('P: {}'.format(rate_text_p))
            notes += self._rate_parse_note('P', event.rate_kg_p_ha)
        if rate_text_k:
            summary_parts.append('K: {}'.format(rate_text_k))
            notes += self._rate_parse_note('K', event.rate_kg_k_ha)
        if rate_text_mg:
            summary_parts.append('Mg: {}'.format(rate_text_mg))
            notes += self._rate_parse_note('Mg', event.rate_kg_mg_ha)
        self.page.LWPlannedEvents.addItem('{} - {}{}'.format(
            date_str, ', '.join(summary_parts), notes))
        self.page.LEPlannedRate.clear()
        self.page.LEPlannedRateP.clear()
        self.page.LEPlannedRateK.clear()
        self.page.LEPlannedRateMg.clear()

    def _rate_parse_note(self, nutrient_label, rate_kg_ha, not_understood_consequence=''):
        """" (N: read as X kg N/ha)", or a "not understood" warning if
        ``rate_kg_ha`` is None, for one nutrient - see
        FertilizerEvent's rate_kg_n_ha/rate_kg_p_ha/rate_kg_k_ha/
        rate_kg_mg_ha docstrings for the best-effort parse this confirms
        or flags. Without this, a typo or an unparseable rate silently
        contributes nothing to that nutrient's balance with no indication
        anywhere that that happened."""
        if rate_kg_ha is None:
            return self.tr(' ({label}: rate not understood as a number{consequence})').format(
                label=nutrient_label, consequence=not_understood_consequence)
        return self.tr(' ({label}: read as {rate:.0f} kg {label}/ha)').format(
            label=nutrient_label, rate=rate_kg_ha)

    def remove_planned_event(self):
        row = self.page.LWPlannedEvents.currentRow()
        if row < 0:
            report_warning(self.tr('Select a planned application to remove first.'))
            return
        self.page.LWPlannedEvents.takeItem(row)
        del self._planned_events[row]

    # ------------------------------------------------------------------
    # Simulation
    # ------------------------------------------------------------------

    def run_simulation(self):
        """Gathers this run's inputs from the page's widgets - which must
        happen here, on the main thread, since a background task's worker
        thread can't safely touch them - and hands the slow work (Open-
        Meteo fetch, per-application analysis, season balance, per-cell
        stress map) off to a background _RunSimulationTask, so the UI
        doesn't freeze while it runs. See :meth:`_compute_simulation` for
        that work and :meth:`_on_simulation_task_finished`/
        :meth:`_apply_simulation_result` for how the result gets rendered
        once it's done."""
        if not self.is_licensed():
            report_warning(self.tr(
                'The crop simulation is a Pro feature. Please activate a '
                'license key above first.'))
            return
        if self._running_task is not None:
            report_warning(self.tr(
                'A simulation is already running - please wait for it to finish.'))
            return
        field_name = self.page.CBField.currentText()
        if not field_name or is_placeholder(field_name):
            report_warning(self.tr('Please select a field first.'))
            return
        date_from = self.page.DEFrom.date().toString('yyyy-MM-dd')
        date_to = self.page.DETo.date().toString('yyyy-MM-dd')
        if date_from >= date_to:
            report_warning(self.tr(
                'The "to date" must be later than the "from date".'))
            return
        override_crop = self._current_crop_override()
        growth_stop_date = None
        if self.page.CBGrowthStopEnabled.isChecked():
            growth_stop_date = self.page.DEGrowthStop.date().toString('yyyy-MM-dd')
            if growth_stop_date < date_from:
                report_warning(self.tr(
                    'The "growth stopped early on" date must be on or after '
                    'the "from" date.'))
                return

        inputs = _SimulationInputs(
            field_name=field_name, date_from=date_from, date_to=date_to,
            override_crop=override_crop, planned_events=list(self._planned_events),
            growth_stop_date=growth_stop_date)
        task = _RunSimulationTask(self.tr('Crop simulation'), self, inputs)
        self._running_task = task
        self._set_running_state(True)
        if getattr(self.parent, 'test_mode', False):
            # Deterministic and synchronous in tests - no real thread pool
            # or Qt event loop pumping needed, so this still behaves like
            # a plain blocking call from a test's point of view, even
            # though it goes through the exact same run()/finished() split
            # production code uses via the real task manager.
            success = task.run()
            task.finished(success)
        else:
            QgsApplication.taskManager().addTask(task)


    def _on_simulation_task_finished(self, task, success):
        """QgsTask.finished()'s callback - always runs on the main thread
        (see :class:`_RunSimulationTask`'s docstring), even though the
        task's own run() ran on a worker thread, so this is where it's
        safe to touch self.page/self.settings_dlg again."""
        self._running_task = None
        self._set_running_state(False)
        if not success:
            if task.error is not None:
                report_error(self.tr('The simulation failed: {error}').format(
                    error=str(task.error)))
            elif not task.isCanceled():
                report_error(self.tr('The simulation failed for an unknown reason.'))
            return
        if task.result is not None:
            self._apply_simulation_result(task.result)

    def _apply_simulation_result(self, result):
        """Renders a _SimulationResult onto the page/settings dialog - the
        main-thread half of what run_simulation() used to do in one
        synchronous pass before it moved to a background task; see
        :meth:`_compute_simulation` for the other half."""
        for message in result.warnings:
            report_warning(message)
        if result.season is None:
            return  # weather failed to load - nothing else to render
        self._set_crop_label(result.auto_crop, result.override_crop, result.planting_date,
                            result.auto_variety)
        self._render_details(result.results)
        self._render_season(result.season)
        self._render_actual_yield(result.actual_yield_t_ha, result.season.estimated_yield_t_ha)
        self._render_rain_irrigation(result.total_rain_mm, result.total_irrigation_mm,
                                     result.date_from, result.date_to)
        self._render_legacy_irrigation_warning(result.legacy_warning_text)

        # Cached so the Crop model settings popup can recompute a live
        # preview from here without a fresh Open-Meteo/DB round trip.
        self._last_run = {
            'field_name': result.field_name, 'weather': result.weather,
            'clay_pct': result.clay_pct, 'organic_matter_pct': result.organic_matter_pct,
            'crop_for_model': result.crop_for_model,
            'irrigation_by_date': result.irrigation_by_date,
            'fertilizer_kg_n_by_date': result.fertilizer_kg_n_by_date,
            'fertilizer_kg_k_by_date': result.fertilizer_kg_k_by_date,
            'phosphorus_applied_kg_ha': result.phosphorus_applied_kg_ha,
            'magnesium_applied_kg_ha': result.magnesium_applied_kg_ha,
            'spacing_mm': result.spacing_mm,
            # Planting-date anchor/forced-stop override actually used this
            # run - carried into the popup's live preview so it keeps
            # matching the main page instead of silently reverting to
            # date_from-anchored timing on every settings tweak.
            'planting_date': result.planting_date,
            'growth_stop_date': result.growth_stop_date,
            # Varieties actually seen in this run's cells, plus the
            # field-wide one _load_variety resolved (a manual plant.manual
            # entry has no per-cell geometry of its own, so it would never
            # show up in cell_varieties otherwise, even though it's what
            # the season estimate above just used) - populates the Crop
            # model settings popup's variety picker (see
            # _populate_settings_dialog).
            'varieties': sorted(
                set(result.cell_varieties.values())
                | ({result.auto_variety} if result.auto_variety else set())),
        }
        self._cell_polygons = result.cell_polygons
        self._cell_traces = result.cell_traces
        self._cell_varieties = result.cell_varieties
        self._trace_dates = result.trace_dates
        self._cell_water_totals = result.cell_water_totals
        self._cell_yields = result.cell_yields
        self._cell_yields_by_date = result.cell_yields_by_date
        self._setup_slider()

    def _set_running_state(self, running):
        """Disables this tab's inputs and shows/hides the busy spinner
        while a _RunSimulationTask is in flight - see that class's
        docstring for why the disabled controls matter for more than just
        visual feedback."""
        for widget in (self.page.PBRun, self.page.CBField, self.page.CBCrop,
                      self.page.DEFrom, self.page.DETo, self.page.PBAddPlanned,
                      self.page.PBRemovePlanned, self.page.CBGrowthStopEnabled):
            widget.setEnabled(not running)
        # DEGrowthStop's own enabled state otherwise tracks
        # CBGrowthStopEnabled's checked state (see crop_simulation_page.py) -
        # re-enabling it unconditionally here would leave it editable even
        # while its checkbox is unticked. CBCropOther similarly tracks
        # whether CBCrop is currently on the "Other" sentinel (see
        # _toggle_crop_other_field).
        self.page.DEGrowthStop.setEnabled(
            not running and self.page.CBGrowthStopEnabled.isChecked())
        self.page.CBCropOther.setEnabled(
            not running and self.page.CBCropOther.isVisible())
        if running:
            self.page.LStatus.setText(self.tr('Running simulation…'))
            self._show_simulation_spinner()
        else:
            self._hide_simulation_spinner()

    def _show_simulation_spinner(self):
        """Shows the busy spinner in the exact slot the heatmap canvas
        occupies (see widgets/crop_simulation_page.py's mplvl/spinner) -
        juggled in and out of that layout the same way _render_heatmap
        already juggles the canvas itself."""
        if self.canvas is not None:
            self.page.mplvl.removeWidget(self.canvas)
            # hide() before setParent(None), not after - a widget that
            # was visible a moment ago (this one was, it's the live
            # heatmap) stays visible once detached from its parent unless
            # explicitly hidden first, and a visible *parentless* widget
            # is exactly what Qt renders as its own top-level window -
            # the stray popup this was doing on every slider drag.
            self.canvas.hide()
            self.canvas.setParent(None)
            self.canvas = None
        self.page.mplvl.addWidget(self.page.spinner, 0, Qt.AlignmentFlag.AlignCenter)
        self.page.spinner.start()

    def _hide_simulation_spinner(self):
        self.page.spinner.stop()
        self.page.mplvl.removeWidget(self.page.spinner)
        self.page.spinner.hide()
        self.page.spinner.setParent(None)


    def _set_crop_label(self, auto_crop, override_crop, planting_date=None, variety=None):
        if auto_crop:
            if variety and planting_date:
                self.page.LCrop.setText(self.tr(
                    'Crop: {crop} - variety: {variety} (planted {planted}, from '
                    'the planting record)'
                ).format(crop=auto_crop, variety=variety, planted=planting_date))
            elif variety:
                self.page.LCrop.setText(self.tr(
                    'Crop: {crop} - variety: {variety} (from the planting record)'
                ).format(crop=auto_crop, variety=variety))
            elif planting_date:
                self.page.LCrop.setText(self.tr(
                    'Crop: {} (planted {}, from the planting record)'
                ).format(auto_crop, planting_date))
            else:
                self.page.LCrop.setText(
                    self.tr('Crop: {} (from the planting record)').format(auto_crop))
        elif override_crop:
            self.page.LCrop.setText(
                self.tr('Crop: {} (set manually)').format(override_crop))
        else:
            self.page.LCrop.setText(self.tr(
                'Crop: not set - using the default crop profile'))

    # ------------------------------------------------------------------
    # Crop model settings popup
    # ------------------------------------------------------------------

    def open_crop_settings(self):
        """Opens the Crop model settings popup for whichever crop the last
        run used (or the crop override combo, if no run has happened yet).
        See widgets/crop_settings_dialog.py and
        support_scripts/crop_model_settings.py."""
        crop_name = (self._last_run['crop_for_model'] if self._last_run
                    else self._current_crop_override())
        if not crop_name:
            report_warning(self.tr(
                'Run a simulation first, or pick a crop in "Use crop" above, '
                'so there\'s something to configure settings for.'))
            return
        self._populate_settings_dialog(crop_name)
        self.settings_dlg.show()
        self.settings_dlg.exec()

    def _populate_settings_dialog(self, crop_name):
        """Opens the popup for ``crop_name``: fills the variety picker
        from the last run's per-cell data (:attr:`_last_run`'s
        ``'varieties'`` - see :meth:`_apply_simulation_result`) and loads that
        crop's own (no-variety) settings, since a crop-level row is what
        applies to any cell without a more specific variety of its own."""
        self._settings_crop_name = crop_name
        dlg = self.settings_dlg
        varieties = self._last_run.get('varieties', []) if self._last_run else []
        dlg.CBVariety.blockSignals(True)
        dlg.CBVariety.clear()
        dlg.CBVariety.addItem(self.tr('(crop default - no variety)'))
        for variety in varieties:
            dlg.CBVariety.addItem(variety)
        dlg.CBVariety.setCurrentIndex(0)
        dlg.CBVariety.blockSignals(False)
        self._load_settings_for_current_variety()

    def _load_settings_for_current_variety(self):
        """(Re)loads the spin boxes and heading text for whichever crop/
        variety combination is currently selected in the popup - called
        once by :meth:`_populate_settings_dialog` and again every time
        CBVariety's selection changes."""
        dlg = self.settings_dlg
        crop_name = self._settings_crop_name
        variety = dlg.CBVariety.currentText().strip() if dlg.CBVariety.currentIndex() > 0 else ''
        self._settings_variety = variety
        model = crop_model_settings.effective_crop_model(
            self.db, crop_name, variety=variety or None)
        if variety:
            dlg.LCropName.setText(
                self.tr('Crop: {crop} - variety: {variety}').format(
                    crop=crop_name, variety=variety))
            dlg.LModelHeading.setText(self.tr(
                '<b>Crop model</b> - saved for "{crop}" variety "{variety}", used '
                'for every field/run using that variety from now on. A field '
                'left unchanged here is inherited from "{crop}"\'s own settings.'
            ).format(crop=crop_name, variety=variety))
        else:
            dlg.LCropName.setText(self.tr('Crop: {}').format(crop_name))
            dlg.LModelHeading.setText(self.tr(
                '<b>Crop model</b> - saved for this crop name, used for every '
                'field/run from now on:'))
        model_spin_boxes = [getattr(dlg, attr) for attr, _field in _MODEL_SPIN_FIELDS]
        soil_spin_boxes = [dlg.SBClay, dlg.SBOrganicMatter, dlg.SBSpacing]
        for spin_box in model_spin_boxes + soil_spin_boxes:
            spin_box.blockSignals(True)
        for attr, field_name in _MODEL_SPIN_FIELDS:
            getattr(dlg, attr).setValue(getattr(model, field_name))
        if self._last_run:
            dlg.SBClay.setValue(self._last_run['clay_pct'] or 0.0)
            dlg.SBOrganicMatter.setValue(self._last_run['organic_matter_pct'] or 0.0)
            dlg.SBSpacing.setValue(self._last_run.get('spacing_mm') or 0.0)
        for spin_box in model_spin_boxes + soil_spin_boxes:
            spin_box.blockSignals(False)
        # Read back (not just getattr(model, field)) so the baseline
        # _save_crop_settings diffs against has already been through each
        # spin box's own rounding (setDecimals varies per field, e.g.
        # SBNUptakeSteepness's 4 vs SBSeasonEndGdd's 0) - comparing against
        # the raw unrounded model value would flag an untouched field as
        # "changed" purely from that rounding and over-save it.
        self._settings_starting_values = {
            attr: getattr(dlg, attr).value() for attr, _field in _MODEL_SPIN_FIELDS}
        dlg.LSettingsStatus.setText('')
        self._recompute_settings_preview()

    def _dialog_crop_model(self):
        """The CropModel the settings dialog's current spin-box values
        describe - the base model for whichever crop/variety this popup
        is currently open for, with the dialog's editable "Crop model"
        fields (both the always-visible ones and the "Advanced" curve-
        shape ones) applied on top (not yet saved)."""
        base = crop_model_settings.effective_crop_model(
            self.db, self._settings_crop_name, variety=self._settings_variety or None)
        dlg = self.settings_dlg
        overrides = {field: getattr(dlg, attr).value() for attr, field in _MODEL_SPIN_FIELDS}
        return dataclasses_replace(base, **overrides)

    def _recompute_settings_preview(self):
        """Recomputes the season estimate using the settings dialog's
        current (possibly unsaved) values and the last run's cached
        weather/events - no network/DB round trip, so this is cheap enough
        to run on every spin-box change for a genuinely live preview.

        This always previews against the field-wide weather/irrigation/
        fertilizer of the last run, even for a variety - a "what if every
        cell used this variety's settings" sandbox, the same spirit as
        the "This run's soil" what-if section below it."""
        dlg = self.settings_dlg
        crop_name = self._settings_crop_name
        if not crop_name:
            dlg.TEResults.setPlainText(self.tr('No crop selected.'))
            return
        model = self._dialog_crop_model()
        # The curve chart is a pure function of model - draw it regardless
        # of whether a run has happened yet to preview the text below.
        self._render_curve_chart(model)
        if not self._last_run:
            dlg.TEResults.setPlainText(self.tr(
                'Run a simulation on the main page first to see a live estimate '
                'here - these settings will apply to it once you do.'))
            return
        season = estimate_season(
            self._last_run['weather'], crop_name,
            dlg.SBClay.value(), dlg.SBOrganicMatter.value(),
            self._last_run['irrigation_by_date'],
            fertilizer_kg_n_by_date=self._last_run['fertilizer_kg_n_by_date'],
            fertilizer_kg_k_by_date=self._last_run['fertilizer_kg_k_by_date'],
            phosphorus_applied_kg_ha=self._last_run['phosphorus_applied_kg_ha'],
            magnesium_applied_kg_ha=self._last_run['magnesium_applied_kg_ha'],
            crop_model=model, spacing_mm=dlg.SBSpacing.value(),
            planting_date=self._last_run.get('planting_date'),
            harvest_date=self._last_run.get('growth_stop_date'))
        dlg.TEResults.setPlainText(self._season_full_text(season))

    def _render_curve_chart(self, model):
        """Draws ``model``'s water-demand (Kc) and nitrogen/potassium-uptake
        curves in the settings popup's "Advanced" section (see
        widgets/crop_settings_dialog.py's ``curve_chart_widget``) - a pure
        function of the model, so it updates on every spin-box change with
        no DB/network round trip, the same as :meth:`_recompute_settings_preview`.

        The primary (bottom) x-axis is cumulative growing-degree-days (GDD)
        - what the model actually runs on, and the only axis available
        with no run yet (this is called on every spin-box change,
        regardless). When a run's weather is cached (:attr:`_last_run`),
        a second (top) x-axis is added showing the calendar date each GDD
        tick actually fell on in that run - see
        :meth:`_gdd_ticks_to_dates`. This is deliberately not a generic/
        universal calendar mapping: the same GDD threshold lands on a
        different date depending on the actual weather that year, which is
        the whole point of driving the model by GDD rather than the
        calendar in the first place (see widgets/crop_simulation_page.py's
        "Crop duration" ABOUT_TEXT section) - so it's explicitly labelled
        as coming from that one run, not treated as a fixed axis.

        A bare Figure(), not pyplot.subplots() - see _render_heatmap's
        comment for why: pyplot's global figure registry both leaks memory
        and can pop up a stray native window when a figure is rebuilt
        repeatedly, which this is (on every spin-box change)."""
        dlg = self.settings_dlg
        fig = Figure(figsize=(5.0, 3.0))
        ax = fig.add_subplot(111)
        span = max(1.0, model.season_end_gdd)
        gdd_values = [span * i / 200.0 for i in range(201)]
        kc_values = [crop_models.crop_coefficient(model, g) for g in gdd_values]
        n_values = [crop_models.n_uptake_fraction(model, g) for g in gdd_values]
        k_values = [crop_models.k_uptake_fraction(model, g) for g in gdd_values]
        ax.plot(gdd_values, kc_values, color='#2b6cb0', label=self.tr('Water demand (Kc)'))
        ax.set_xlabel(self.tr('Cumulative GDD'))
        ax.set_ylabel(self.tr('Kc'), color='#2b6cb0')
        ax.tick_params(axis='y', labelcolor='#2b6cb0')
        ax.set_xlim(0.0, span)
        ax2 = ax.twinx()
        ax2.plot(gdd_values, n_values, color='#2f855a', label=self.tr('N uptake (cumulative)'))
        ax2.plot(gdd_values, k_values, color='#805ad5',
                label=self.tr('K uptake (cumulative)'))
        ax2.set_ylabel(self.tr('Nutrient uptake fraction'), color='#2f855a')
        ax2.set_ylim(0.0, 1.05)
        ax2.tick_params(axis='y', labelcolor='#2f855a')
        lines1, labels1 = ax.get_legend_handles_labels()
        lines2, labels2 = ax2.get_legend_handles_labels()
        ax.legend(lines1 + lines2, labels1 + labels2, loc='lower right', fontsize='small')

        weather = self._last_run['weather'] if self._last_run else None
        if weather:
            start_date = (self._last_run.get('planting_date')
                          or min(w.date for w in weather))
            # get_xticks() can hand back "nice round number" ticks that
            # overshoot the axis's actual [0, span] range (e.g. a tick at
            # -100 or one past season_end_gdd) - meaningless as a calendar
            # date, so drop those before mapping.
            gdd_ticks = [t for t in ax.get_xticks() if 0.0 <= t <= span]
            tick_dates = self._gdd_ticks_to_dates(
                weather, model.gdd_base_c, start_date, gdd_ticks)
            if any(tick_dates):
                ax_dates = ax.twiny()
                ax_dates.set_xlim(ax.get_xlim())
                ax_dates.set_xticks(gdd_ticks)
                ax_dates.set_xticklabels(
                    [d[5:] if d else '' for d in tick_dates],
                    rotation=45, fontsize=7, ha='left')
                ax_dates.set_xlabel(
                    self.tr('Calendar date (MM-DD) in the last run\'s weather, '
                            'from {start}').format(start=start_date), fontsize=8)
        fig.tight_layout()
        if dlg.curve_canvas is not None:
            dlg.curve_chart_layout.removeWidget(dlg.curve_canvas)
            dlg.curve_canvas.hide()  # see _show_simulation_spinner's comment
            dlg.curve_canvas.setParent(None)
        dlg.curve_canvas = FigureCanvas(fig)
        dlg.curve_canvas.setWindowFlags(Qt.WindowType.Widget)
        dlg.curve_chart_layout.addWidget(dlg.curve_canvas)
        dlg.curve_canvas.draw()

    @staticmethod
    def _gdd_ticks_to_dates(weather, gdd_base_c, start_date, gdd_ticks):
        """The calendar date (``YYYY-MM-DD``) each value in ``gdd_ticks``
        was first reached by, accumulating growing-degree-days (GDD) day
        by day from ``start_date`` through ``weather`` - the same
        accumulation season_water_model._daily_water_balance itself does
        (same :func:`crop_models.growing_degree_days` call, oldest day
        first), so what :meth:`_render_curve_chart` labels the calendar
        axis with matches what a real run against this weather would
        actually do. A tick beyond what ``weather`` covers (season runs
        longer than the analysed/fetched period) gets ``None``.

        Returns
        -------
        list
            Same length/order as ``gdd_ticks``.
        """
        daily = sorted(
            (w for w in weather if w.date >= start_date and w.temp_mean_c is not None),
            key=lambda w: w.date)
        order = sorted(range(len(gdd_ticks)), key=lambda i: gdd_ticks[i])
        dates = [None] * len(gdd_ticks)
        cumulative = 0.0
        pos = 0
        for w in daily:
            cumulative += crop_models.growing_degree_days(w.temp_mean_c, gdd_base_c)
            while pos < len(order) and cumulative >= gdd_ticks[order[pos]]:
                dates[order[pos]] = w.date
                pos += 1
            if pos >= len(order):
                break
        return dates

    def _save_crop_settings(self):
        dlg = self.settings_dlg
        crop_name = self._settings_crop_name
        if not crop_name:
            return
        variety = self._settings_variety
        # Only what's actually different from the dialog's starting values
        # (see _load_settings_for_current_variety) - not every field the
        # dialog has, since a variety with nothing of its own touched
        # should keep inheriting its crop's settings (see
        # crop_model_settings.effective_crop_model), not have all 20
        # fields frozen in at whatever the crop's current defaults happen
        # to be right now.
        overrides = {
            field: getattr(dlg, attr).value() for attr, field in _MODEL_SPIN_FIELDS
            if getattr(dlg, attr).value() != self._settings_starting_values.get(attr)}
        try:
            crop_model_settings.save_overrides(self.db, crop_name, variety, **overrides)
        except ValueError as e:
            # A curve-shape combination crop_models.validate_shape rejected
            # (e.g. stages out of order) - the user's fault, not a bug, so
            # this is a warning, not report_error, and nothing was saved.
            report_warning(self.tr(
                'Could not save - {error} Fix the "Advanced" values above '
                'and try again.').format(error=str(e)))
            return
        if variety:
            dlg.LSettingsStatus.setText(self.tr(
                'Saved - every field using "{crop}" variety "{variety}" will use '
                'these settings from now on. Re-run the simulation to see it '
                'reflected in the stress map.').format(crop=crop_name, variety=variety))
            report_success(self.tr('Crop model settings saved for {crop} / {variety}.').format(
                crop=crop_name, variety=variety))
        else:
            dlg.LSettingsStatus.setText(self.tr(
                'Saved - every field using "{crop}" will use these settings from '
                'now on.').format(crop=crop_name))
            report_success(self.tr('Crop model settings saved for {crop}.').format(crop=crop_name))
        if self._last_run and self._last_run['crop_for_model'] == crop_name and not variety:
            # Reflect the newly-saved crop-level settings in the main
            # page's summary without needing a full "Run simulation"
            # click again. A variety-level save never changes that
            # field-wide number - the season estimate stays single-crop/
            # field-wide by design (see module docstring); only the
            # per-cell stress map is variety-aware.
            season = estimate_season(
                self._last_run['weather'], crop_name,
                self._last_run['clay_pct'], self._last_run['organic_matter_pct'],
                self._last_run['irrigation_by_date'],
                fertilizer_kg_n_by_date=self._last_run['fertilizer_kg_n_by_date'],
                fertilizer_kg_k_by_date=self._last_run['fertilizer_kg_k_by_date'],
                phosphorus_applied_kg_ha=self._last_run['phosphorus_applied_kg_ha'],
                magnesium_applied_kg_ha=self._last_run['magnesium_applied_kg_ha'],
                crop_model=self._dialog_crop_model(),
                spacing_mm=self._last_run.get('spacing_mm'),
                planting_date=self._last_run.get('planting_date'),
                harvest_date=self._last_run.get('growth_stop_date'))
            self._render_season(season)

    def _reset_crop_settings(self):
        crop_name = self._settings_crop_name
        if not crop_name:
            return
        variety = self._settings_variety
        crop_model_settings.reset_overrides(self.db, crop_name, variety)
        # Reload in place (keeps the variety picker's current selection),
        # rather than _populate_settings_dialog which would rebuild the
        # picker and jump back to "crop default".
        self._load_settings_for_current_variety()
        if variety:
            self.settings_dlg.LSettingsStatus.setText(self.tr(
                'Reset - "{crop}" variety "{variety}" now inherits "{crop}"\'s '
                'own settings.').format(crop=crop_name, variety=variety))
            report_success(self.tr('Crop model settings for {crop} / {variety} reset.').format(
                crop=crop_name, variety=variety))
        else:
            self.settings_dlg.LSettingsStatus.setText(
                self.tr('Reset to the built-in default for {crop}.').format(crop=crop_name))
            report_success(self.tr('Crop model settings for {crop} reset to default.').format(
                crop=crop_name))

    # ------------------------------------------------------------------
    # Field-wide data loading (fertilizer/soil/crop/weather/irrigation)
    # ------------------------------------------------------------------


    def _render_legacy_irrigation_warning(self, warning_text):
        """Sets the legacy-irrigation warning label to ``warning_text``
        (see :meth:`_compute_legacy_irrigation_warning`) - the widget-
        touching half, kept separate so the DB-checking half can safely
        run on a background thread (see :meth:`_compute_simulation`)."""
        self.page.LLegacyIrrigationWarning.setText(warning_text)


    def _check_field_year_data(self):
        """PBCheckData.clicked - populates TWDataInventory with
        :meth:`_field_year_inventory`'s results for whatever field/year is
        currently selected on the Data inventory tab. Runs synchronously:
        six lightweight COUNT queries for one field/year, nowhere near the
        "needs a background task" territory :class:`_RunSimulationTask`'s
        work is."""
        field_name = self.page.CBInventoryField.currentText()
        if not field_name or is_placeholder(field_name):
            report_warning(self.tr('Please select a field first.'))
            return
        year = self.page.SBInventoryYear.value()
        rows = self._field_year_inventory(field_name, year)
        table = self.page.TWDataInventory
        table.setRowCount(len(rows))
        for row_idx, (label, op_key, found, count, optional) in enumerate(rows):
            table.setItem(row_idx, 0, QTableWidgetItem(label))
            if found:
                status_text = self.tr('✓ Found')
            elif optional:
                status_text = self.tr('○ Optional (not on file)')
            else:
                status_text = self.tr('✗ Missing')
            table.setItem(row_idx, 1, QTableWidgetItem(status_text))
            table.setItem(row_idx, 2, QTableWidgetItem(str(count)))
            table.setCellWidget(
                row_idx, 3, self._build_inventory_action(op_key, found, field_name, year))

    def _build_inventory_action(self, op_key, found, field_name, year):
        """The Action-column button for one :meth:`_field_year_inventory`
        row - ``None`` (no button) when that category is already found.
        Weather fetches inline (reuses
        :meth:`import_data.handle_weather.WeatherData._start_fetch_one` -
        the exact background-task/overwrite-confirm flow "Add data ->
        Weather" already uses); every other missing category jumps to
        "Add data", pre-filled - Irrigation has no manual form at all, so
        that jump opens the Raindancer dialog directly (see
        ``AddDataForm._open``'s own ``picker_action`` branch), the rest
        open that operation's manual form with the field pre-selected."""
        if found:
            return None
        if op_key == 'opWeather':
            button = QPushButton(self.tr('Load weather'))
            button.clicked.connect(lambda: self._load_weather_for_gap(field_name, year))
            return button
        label = (self.tr('Import (Raindancer)') if op_key == 'opIrrigation'
                else self.tr('Add manual entry'))
        button = QPushButton(label)
        button.clicked.connect(lambda: self._open_add_data_for_gap(op_key, field_name))
        return button

    def _open_add_data_for_gap(self, op_key, field_name):
        """Switches the dock to "Add data" and opens ``op_key``'s card,
        pre-filled with field_name - see widgets/add_data_form.py's
        ``OPERATIONS``/``AddDataForm._open``. The sidebar highlight
        follows automatically (``GeoDataFarm_dockwidget.py``'s
        ``_sync_sidebar``, driven by ``tabWidget.currentChanged``) - no
        need to touch the sidebar list directly."""
        dock = self.parent.dock_widget
        dock.tabWidget.setCurrentWidget(dock.tabAddData)
        form = self.parent.add_data_form
        form._open(op_key)
        form.cbField.setCurrentText(field_name)

    def _load_weather_for_gap(self, field_name, year):
        """Fetches and stores a full calendar year of weather for
        field_name - the "Load weather" action for a missing Weather row,
        reusing ``WeatherData._start_fetch_one`` exactly as "Add data ->
        Weather"'s own "Fetch weather" button does (background task,
        overwrite-confirm, ``weather.<field>_weather_<year>`` - see
        :meth:`_dated_table_exists`)."""
        self.parent.weather_data._start_fetch_one(field_name, f'{year}-01-01', f'{year}-12-31')


    # ------------------------------------------------------------------
    # Per-cell stress map
    # ------------------------------------------------------------------


    def _current_field_name(self):
        return self.page.CBField.currentText()

    def _setup_slider(self):
        n = len(self._trace_dates)
        self.page.SLDate.blockSignals(True)
        self.page.SLDate.setEnabled(n > 0)
        self.page.SLDate.setMinimum(0)
        self.page.SLDate.setMaximum(max(0, n - 1))
        self.page.SLDate.setValue(max(0, n - 1))  # default: the latest date
        self.page.SLDate.blockSignals(False)
        self.page.LSliderDate.setText(self._trace_dates[-1] if n else '-')
        self._render_heatmap(self._trace_dates[-1] if n else None)

    def _on_slider_changed(self, index):
        if not self._trace_dates or not (0 <= index < len(self._trace_dates)):
            return
        date_str = self._trace_dates[index]
        self.page.LSliderDate.setText(date_str)
        self._render_heatmap(date_str)

    def _change_map_mode(self, _index):
        """CBMapMode.currentIndexChanged - shows/hides LRainIrrigation and
        re-renders the heatmap at the slider's current date so switching
        between the stress, rain+irrigation and yield views doesn't need a
        fresh run (see _render_heatmap's map_mode branches)."""
        self.page.LRainIrrigation.setVisible(self.page.CBMapMode.currentData() == 'rain_irrigation')
        current = (self._trace_dates[self.page.SLDate.value()]
                  if self._trace_dates else None)
        self._render_heatmap(current)

    def _update_map_legend(self, date_str=None):
        """Updates the legend for the active field-map mode. Yield colors
        use the same low-to-high range as the cells currently rendered."""
        if self.page.CBMapMode.currentData() != 'yield':
            self.page.LMapLegend.setText(
                self.tr('Timing-risk markers / stress map legend:')
                + ' <font color="green">●</font> ' + self.tr('Low risk')
                + ' <font color="orange">●</font> ' + self.tr('Moderate risk')
                + ' <font color="red">●</font> ' + self.tr('High risk')
                + ' <font color="gray">●</font> '
                + self.tr('Unknown (no weather data)'))
            return
        cell_values = {
            cid: self._cell_yields_by_date.get(cid, {}).get(
                date_str, self._cell_yields.get(cid))
            for cid in self._cell_polygons}
        values = [v for v in cell_values.values() if v is not None]
        minimum = min(values, default=0.0)
        maximum = max(values, default=0.0)
        self.page.LMapLegend.setText(
            self.tr('Predicted yield:')
            + ' <font color="#d73027">●</font> '
            + self.tr('Low ({minimum:.1f} t/ha)').format(minimum=minimum)
            + ' <font color="#fee08b">●</font> '
            + self.tr('Medium')
            + ' <font color="#1a9850">●</font> '
            + self.tr('High ({maximum:.1f} t/ha)').format(maximum=maximum)
            + ' <font color="gray">●</font> '
            + self.tr('No estimate'))

    def _render_heatmap(self, date_str):
        # A bare Figure(), not pyplot's plt.subplots(): pyplot keeps every
        # figure it creates registered in its own global state until
        # explicitly closed, which - for a figure rebuilt on every slider
        # tick - both leaks memory and can make a stray native window pop
        # up outside the embedded canvas (matplotlib's Qt/pyplot
        # interaction, not something this code controls once a figure is
        # pyplot-tracked). A plain Figure never enters that registry.
        fig = Figure()
        ax = fig.add_subplot(111)
        # CBMapMode also switches this map (see _change_map_mode) between
        # the day-of stress reading, a cumulative rain+irrigation-received
        # reading (self._cell_water_totals - see _compute_cell_traces) and
        # a season-end predicted-yield reading (self._cell_yields - not
        # date-dependent, so it doesn't need date_str), each with its own
        # colormap/title so none are ever mistaken for one another.
        map_mode = self.page.CBMapMode.currentData()
        self._update_map_legend(date_str)
        if map_mode == 'yield' and self._cell_polygons:
            cell_values = {
                cid: self._cell_yields_by_date.get(cid, {}).get(
                    date_str, self._cell_yields.get(cid))
                for cid in self._cell_polygons}
            values = [v for v in cell_values.values() if v is not None]
            value_min = min(values, default=0.0)
            max_value = max(
                (v for v in cell_values.values() if v is not None), default=0.0)
            cmap = mpl.colormaps['RdYlGn']
            patches, colors = [], []
            for cell_id, polygon_wkt in self._cell_polygons.items():
                value = cell_values.get(cell_id)
                geom = shapely_wkt.loads(polygon_wkt)
                patches.append(MplPolygon(list(geom.exterior.coords), closed=True))
                color_fraction = ((value - value_min) / (max_value - value_min)
                                  if value is not None and max_value > value_min
                                  else 0.5)
                colors.append(cmap(color_fraction) if value is not None
                              else (0.6, 0.6, 0.6, 1.0))
            ax.add_collection(PatchCollection(patches, facecolor=colors, edgecolor='none'))
            ax.autoscale_view()
            ax.set_title(self.tr(
                'Predicted yield (darkest green = {max:.1f} t/ha)').format(max=max_value))
        elif date_str is not None and self._cell_polygons:
            if map_mode == 'rain_irrigation':
                cell_values = {cid: self._cell_water_totals.get(cid, {}).get(date_str)
                              for cid in self._cell_polygons}
                max_value = max(
                    (v for v in cell_values.values() if v is not None), default=0.0)
                cmap = mpl.colormaps['Blues']
                patches, colors = [], []
                for cell_id, polygon_wkt in self._cell_polygons.items():
                    value = cell_values[cell_id]
                    geom = shapely_wkt.loads(polygon_wkt)
                    patches.append(MplPolygon(list(geom.exterior.coords), closed=True))
                    colors.append(cmap(value / max_value) if value is not None and max_value
                                  else (0.6, 0.6, 0.6, 1.0))
                ax.add_collection(PatchCollection(patches, facecolor=colors, edgecolor='none'))
                ax.autoscale_view()
                ax.set_title(self.tr(
                    'Cumulative rain + irrigation through {date} (darkest = {max:.0f} mm)'
                ).format(date=date_str, max=max_value))
            else:
                cmap = mpl.colormaps['RdYlGn']
                patches, colors = [], []
                for cell_id, polygon_wkt in self._cell_polygons.items():
                    point = self._cell_traces.get(cell_id, {}).get(date_str)
                    geom = shapely_wkt.loads(polygon_wkt)
                    patches.append(MplPolygon(list(geom.exterior.coords), closed=True))
                    colors.append(cmap(point.wetness_fraction) if point is not None
                                  else (0.6, 0.6, 0.6, 1.0))
                ax.add_collection(PatchCollection(patches, facecolor=colors, edgecolor='none'))
                ax.autoscale_view()
                ax.set_title(self.tr('Field water stress on {}').format(date_str))
        else:
            ax.text(0.5, 0.5, self.tr('Run a simulation to see the field stress map.'),
                    ha='center', va='center', transform=ax.transAxes)
        ax.set_aspect('equal')
        ax.set_xticks([])
        ax.set_yticks([])
        if self.canvas is not None:
            self.page.mplvl.removeWidget(self.canvas)
            # The actual cause of the stray popup on every slider drag:
            # this canvas was visible a moment ago (it's the previous
            # day's heatmap), and setParent(None) alone doesn't hide a
            # widget that was already visible - it just detaches it,
            # leaving Qt to render it as its own top-level window since
            # it's now both visible and parentless. hide() first closes
            # that gap. See _show_simulation_spinner's matching comment.
            self.canvas.hide()
            self.canvas.setParent(None)
        self.canvas = FigureCanvas(fig)
        # Belt-and-braces against the same stray-window risk _plt.ioff()
        # (module top) targets from a different angle: force this to
        # always be treated as a plain child widget, never its own
        # top-level window, regardless of what triggers it.
        self.canvas.setWindowFlags(Qt.WindowType.Widget)
        self.page.mplvl.addWidget(self.canvas)
        self.canvas.draw()

    # ------------------------------------------------------------------
    # Field-wide rendering (per-application detail, season estimate)
    # ------------------------------------------------------------------

    def _render_details(self, results):
        self.page.TEDetails.setPlainText('\n\n'.join(
            '{date} [{tier} model - {crop}, {risk} risk]: {detail}{rate_notes}'.format(
                date=r.date, tier=r.tier, crop=r.crop_model, risk=r.risk,
                detail=r.detail, rate_notes=self._event_result_rate_notes(r))
            for r in results))
        self.page.LStatus.setText(summarize(results))

    def _event_result_rate_notes(self, result):
        """N's note always shows (a rate_kg_n_ha of None is always
        meaningful - see _rate_parse_note - regardless of source), but
        P/K/Mg only show a *positive* confirmation when a rate was
        actually parsed. EventResult (unlike the FertilizerEvent
        add_planned_event works from) doesn't carry the raw rate_text, so
        None here can't be told apart from "no rate given for this
        nutrient at all" (true for essentially every logged/imported
        event today, since none of the ferti.manual/imported tables have
        P/K/Mg columns wired up yet) - staying silent for those three
        avoids flagging every ordinary N-only application as if its P/K/Mg
        were typoed."""
        notes = self._rate_parse_note('N', result.rate_kg_n_ha,
            self.tr(' - won\'t count toward the nitrogen balance, and '
                    'can\'t use the advanced timing model'))
        for label, rate in (('P', result.rate_kg_p_ha), ('K', result.rate_kg_k_ha),
                           ('Mg', result.rate_kg_mg_ha)):
            if rate is not None:
                notes += self._rate_parse_note(label, rate)
        return notes

    def _render_season(self, season):
        """Shows a one-line pointer on the main page - the full breakdown
        (see :meth:`_season_full_text`) lives in the Crop model settings
        popup instead, next to the controls that actually change it."""
        if season.estimated_yield_t_ha is None:
            self.page.LSeasonEstimate.setText(
                self.tr('Irrigation/yield estimate: {note}').format(note=season.note))
            return
        pct_of_potential = (
            season.estimated_yield_t_ha / season.potential_yield_t_ha * 100
            if season.potential_yield_t_ha else 0.0)
        self.page.LSeasonEstimate.setText(self.tr(
            'Estimated yield ({crop}): {yield_t:.1f} t/ha ({pct:.0f}% of the '
            '{potential:.1f} t/ha well-managed baseline) - open "Crop model '
            'settings" above for the full breakdown and to adjust these '
            'assumptions.'
        ).format(crop=season.crop_model, yield_t=season.estimated_yield_t_ha,
                pct=pct_of_potential, potential=season.potential_yield_t_ha))

    def _render_actual_yield(self, actual_t_ha, predicted_t_ha):
        """Shows how the run's predicted yield compares to what the field
        actually produced, right under _render_season's estimate - see
        _load_actual_yield_t_ha. Hidden (rather than blank) when there's
        nothing to compare, e.g. a future/not-yet-harvested season, so it
        doesn't leave an empty line."""
        if actual_t_ha is None:
            self.page.LActualYield.hide()
            return
        diff_pct = ((predicted_t_ha - actual_t_ha) / actual_t_ha * 100
                   if predicted_t_ha is not None and actual_t_ha else 0.0)
        direction = self.tr('over-estimated') if diff_pct >= 0 else self.tr('under-estimated')
        self.page.LActualYield.setText(self.tr(
            'Actual harvested yield: {actual:.1f} t/ha (model predicted {predicted:.1f} '
            't/ha - {diff:.0f}% {direction}).'
        ).format(actual=actual_t_ha, predicted=predicted_t_ha or 0.0,
                 diff=abs(diff_pct), direction=direction))
        self.page.LActualYield.show()

    def _render_rain_irrigation(self, total_rain_mm, total_irrigation_mm, date_from, date_to):
        """Sets LRainIrrigation's text - always computed (unlike
        _render_actual_yield, a run always has a rain figure, even if 0),
        visibility is purely CBMapMode's job (see _change_map_mode), not
        this method's."""
        self.page.LRainIrrigation.setText(self.tr(
            'Total rain: {rain:.0f} mm + irrigation: {irrigation:.0f} mm = {total:.0f} mm '
            '({date_from} - {date_to}).'
        ).format(rain=total_rain_mm, irrigation=total_irrigation_mm,
                 total=total_rain_mm + total_irrigation_mm,
                 date_from=date_from, date_to=date_to))

    def _season_full_text(self, season):
        """The detailed irrigation/water/nitrogen breakdown - shown in the
        Crop model settings popup's live-results area (see
        :meth:`_recompute_settings_preview`)."""
        if season.estimated_yield_t_ha is None:
            return self.tr('Irrigation/yield estimate: {note}').format(note=season.note)
        pct_of_potential = (
            season.estimated_yield_t_ha / season.potential_yield_t_ha * 100
            if season.potential_yield_t_ha else 0.0)
        if season.logged_irrigation_mm > 0:
            irrigation_line = self.tr(
                'You logged {logged:.0f} mm of irrigation for this period; an '
                'estimated {irrig:.0f} mm more would have avoided water stress '
                'on {days} day(s).'
            ).format(logged=season.logged_irrigation_mm,
                    irrig=season.irrigation_need_mm, days=season.water_stress_days)
        else:
            irrigation_line = self.tr(
                'No irrigation logged for this period - an estimated {irrig:.0f} '
                'mm would have avoided water stress on {days} day(s). Log '
                'irrigation from the "Irrigation" card on Add data to refine '
                'this estimate.'
            ).format(irrig=season.irrigation_need_mm, days=season.water_stress_days)
        text = self.tr(
            'Estimated yield ({crop}): {yield_t:.1f} t/ha ({pct:.0f}% of the '
            '{potential:.1f} t/ha well-managed baseline). {irrigation_line} {note}'
        ).format(crop=season.crop_model, yield_t=season.estimated_yield_t_ha,
                pct=pct_of_potential, potential=season.potential_yield_t_ha,
                irrigation_line=irrigation_line, note=season.note)
        if season.limiting_factor == 'nitrogen':
            text += self.tr(
                '\n\nWater alone would have allowed an estimated {water_only:.1f} '
                't/ha - nitrogen is what\'s holding this estimate back.'
            ).format(water_only=season.estimated_yield_water_only_t_ha)
        elif season.limiting_factor == 'heat':
            text += self.tr(
                '\n\nWater alone would have allowed an estimated {water_only:.1f} '
                't/ha - heat stress is what\'s holding this estimate back.'
            ).format(water_only=season.estimated_yield_water_only_t_ha)
        elif season.limiting_factor == 'potassium':
            text += self.tr(
                '\n\nWater alone would have allowed an estimated {water_only:.1f} '
                't/ha - potassium is what\'s holding this estimate back.'
            ).format(water_only=season.estimated_yield_water_only_t_ha)
        return text

    # ------------------------------------------------------------------
    # "Teach your model" - farm-wide accuracy scan + per-crop fitting
    # ------------------------------------------------------------------

    def run_teach_scan(self):
        """"Scan farm" - gathers every field's harvest years into training
        examples (see :meth:`_compute_teach_scan`/:class:`TrainingExample`)
        in the background, so the UI doesn't freeze during what can be a
        genuinely slow farm-wide scan (one Open-Meteo fetch per field, plus
        per-year event/soil/irrigation queries). Shares
        :attr:`_running_task`/:meth:`is_licensed` with "Run simulation" -
        see :class:`_RunTeachScanTask`'s docstring for why."""
        if not self.is_licensed():
            report_warning(self.tr(
                'The crop simulation is a Pro feature. Please activate a '
                'license key above first.'))
            return
        if self._running_task is not None:
            report_warning(self.tr(
                'A simulation is already running - please wait for it to finish.'))
            return
        # Read on the main thread here, not inside _compute_teach_scan
        # itself - that runs on the task's worker thread, where touching
        # self.page is unsafe (see that method's own docstring).
        allow_multiyear_crops = self.page.CBAllowMultiyearCrops.isChecked()
        task = _RunTeachScanTask(
            self.tr('Teach your model - scanning farm'), self, allow_multiyear_crops)
        self._running_task = task
        self.page.PBScanFarm.setEnabled(False)
        self.page.LTeachStatus.setText(self.tr('Scanning farm…'))
        if getattr(self.parent, 'test_mode', False):
            success = task.run()
            task.finished(success)
        else:
            QgsApplication.taskManager().addTask(task)

    def _on_teach_scan_finished(self, task, success):
        """QgsTask.finished()'s callback - always runs on the main thread
        (see :class:`_RunSimulationTask`'s docstring) - safe to touch
        self.page again here."""
        self._running_task = None
        self.page.PBScanFarm.setEnabled(True)
        if not success:
            if task.error is not None:
                report_error(self.tr('The scan failed: {error}').format(error=str(task.error)))
            elif not task.isCanceled():
                report_error(self.tr('The scan failed for an unknown reason.'))
            return
        if task.result is not None:
            examples, skip_reasons = task.result
            self._apply_teach_scan_result(examples, skip_reasons)

    def _apply_teach_scan_result(self, examples, skip_reasons=None, checked_ids=None):
        """Populates TWTeachExamples with one row per
        :class:`TrainingExample`, each pre-checked - a real checkbox
        widget per row (not a checkable QTableWidgetItem), matching the
        rest of this codebase's own checkbox-in-a-cell convention (see
        support_scripts/qt_data.py's _item_flag users elsewhere) closely
        enough while keeping the checkbox trivially readable back out via
        :meth:`_teach_checked_examples`. ``skip_reasons`` (see
        :meth:`_compute_teach_scan`) drives the status text's breakdown of
        what was skipped and why, so "found 0" doesn't read the same
        whether nothing was logged at all or every field/year individually
        failed a different, fixable check - optional (default: none to
        report) since callers that build examples directly, bypassing an
        actual scan, have no skip reasons to give. ``checked_ids`` (a set
        of ``id(example)`` values) is :meth:`_sort_teach_examples`'s own
        way of re-populating this same table in a new order without
        resetting every row back to checked - every other caller wants
        the normal "everything checked to start" behaviour, so it's
        ``None`` (meaning "check every row") everywhere else."""
        self._teach_examples = examples
        self._teach_skip_reasons = skip_reasons
        table = self.page.TWTeachExamples
        table.setRowCount(len(examples))
        for row, ex in enumerate(examples):
            checkbox = QCheckBox()
            checkbox.setChecked(True if checked_ids is None else id(ex) in checked_ids)
            cell = QWidget()
            cell_layout = QHBoxLayout(cell)
            cell_layout.addWidget(checkbox)
            cell_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            table.setCellWidget(row, 0, cell)
            table.setItem(row, 1, QTableWidgetItem(ex.field_name))
            table.setItem(row, 2, QTableWidgetItem(str(ex.year)))
            table.setItem(row, 3, QTableWidgetItem(ex.crop))
            table.setItem(row, 4, QTableWidgetItem(ex.variety or self.tr('(none on file)')))
            table.setItem(row, 5, QTableWidgetItem('{:.1f}'.format(ex.predicted_yield_t_ha)))
            table.setItem(row, 6, QTableWidgetItem('{:.1f}'.format(ex.actual_yield_t_ha)))
            diff_pct = (100.0 * (ex.predicted_yield_t_ha - ex.actual_yield_t_ha)
                       / ex.actual_yield_t_ha if ex.actual_yield_t_ha else 0.0)
            table.setItem(row, 7, QTableWidgetItem('{:+.0f}%'.format(diff_pct)))
            table.setItem(row, 8, QTableWidgetItem(
                ex.limiting_factor or self.tr('(unknown)')))
            planting_label = (ex.season_from if ex.planting_date_logged
                              else self.tr('{} (estimated)').format(ex.season_from))
            table.setItem(row, 9, QTableWidgetItem(planting_label))
        table.resizeColumnsToContents()
        # "Ready to train on" - not just "has harvest data", since that's
        # only the first of several things a field/year needs (a known
        # crop and weather too) - see _compute_teach_scan. The old wording
        # here said "found N with harvest data on file", which read as
        # self-contradictory once the skip breakdown below started showing
        # that most skipped field/years *did* have harvest data and failed
        # a later check instead.
        status = self.tr(
            '{n} field/year combination(s) ready to train on (harvest '
            'data, a known crop, and weather all on file).'
        ).format(n=len(examples))
        if skip_reasons:
            skipped_total = sum(skip_reasons.values())
            breakdown = ', '.join(
                self.tr('{count} with {reason}').format(count=count, reason=reason)
                for reason, count in skip_reasons.most_common())
            status += ' ' + self.tr(
                '{n} other field/year combination(s) not ready yet: {breakdown}.'
            ).format(n=skipped_total, breakdown=breakdown)
        self.page.LTeachStatus.setText(status)

    _TEACH_SORT_KEYS = {
        1: lambda ex: (ex.field_name or '').lower(),
        2: lambda ex: ex.year,
        3: lambda ex: (ex.crop or '').lower(),
        4: lambda ex: (ex.variety or '').lower(),
        5: lambda ex: ex.predicted_yield_t_ha,
        6: lambda ex: ex.actual_yield_t_ha,
        7: lambda ex: (100.0 * (ex.predicted_yield_t_ha - ex.actual_yield_t_ha)
                      / ex.actual_yield_t_ha if ex.actual_yield_t_ha else 0.0),
        8: lambda ex: (ex.limiting_factor or '').lower(),
        9: lambda ex: ex.season_from,
    }

    def _sort_teach_examples(self, column):
        """TWTeachExamples' header-click sort - clicking the same column
        again reverses direction, matching the usual table-sort
        convention. Rebuilds the table from :attr:`_teach_examples` in
        the new order via :meth:`_apply_teach_scan_result` rather than
        QTableWidget's own ``setSortingEnabled``: that only reorders
        ``QTableWidgetItem``s, not a ``setCellWidget`` checkbox like this
        table's own (see that method's docstring for why a real widget
        is used there) - so built-in sorting would silently leave every
        checkbox in its original row while the data moved out from under
        it. Column 0 (the checkbox itself) has no sort key and is
        ignored. Each row's checked state survives the rebuild by object
        identity (``id(example)``), not position, so re-sorting never
        changes what's checked."""
        key_func = self._TEACH_SORT_KEYS.get(column)
        if key_func is None or not self._teach_examples:
            return
        table = self.page.TWTeachExamples
        checked_ids = set()
        for row, ex in enumerate(self._teach_examples):
            cell = table.cellWidget(row, 0)
            checkbox = cell.findChild(QCheckBox) if cell else None
            if checkbox is not None and checkbox.isChecked():
                checked_ids.add(id(ex))

        if self._teach_sort_column == column:
            self._teach_sort_reverse = not self._teach_sort_reverse
        else:
            self._teach_sort_column = column
            self._teach_sort_reverse = False
        sorted_examples = sorted(
            self._teach_examples, key=key_func, reverse=self._teach_sort_reverse)

        self._apply_teach_scan_result(
            sorted_examples, self._teach_skip_reasons, checked_ids=checked_ids)
        table.horizontalHeader().setSortIndicator(
            column, Qt.SortOrder.DescendingOrder if self._teach_sort_reverse
            else Qt.SortOrder.AscendingOrder)

    def _teach_checked_examples(self):
        """The :class:`TrainingExample` for every currently-checked row in
        TWTeachExamples, in row order."""
        table = self.page.TWTeachExamples
        checked = []
        for row in range(table.rowCount()):
            cell = table.cellWidget(row, 0)
            checkbox = cell.findChild(QCheckBox) if cell else None
            if checkbox is not None and checkbox.isChecked():
                checked.append(self._teach_examples[row])
        return checked

    def _train_selected(self):
        """"Train selected" - fits ``potential_yield_t_ha``, ``ky_nitrogen``
        and ``min_relative_yield_nitrogen`` (see :func:`_fit_crop_model`)
        per (crop, variety) - not just per crop - using only the checked
        rows' :class:`TrainingExample`\\ s: a variety can genuinely yield
        enough differently from its crop's default that lumping every
        variety's examples into one crop-wide fit would wash out real,
        learnable signal (see :meth:`_load_variety`). Examples with no
        variety on file group under that crop's own crop-level entry
        (variety ``''``), exactly like :func:`crop_model_settings.
        effective_crop_model` already treats "no variety" as. A group with
        fewer than two checked examples is reported as "not enough" rather
        than silently fit to a single point. Every result line names the
        exact field/year rows that went into it - see the "Teach the
        model" plan and :class:`TrainingExample`'s docstring for why: an
        anonymous "trained on N examples" count would break the link back
        to which data actually produced a given fit."""
        checked = self._teach_checked_examples()
        if not checked:
            report_warning(self.tr(
                'Check at least one field/year row above before training.'))
            return
        by_crop_variety = {}
        for ex in checked:
            key = ((ex.crop or '').strip().lower(), (ex.variety or '').strip().lower())
            by_crop_variety.setdefault(key, []).append(ex)
        self._teach_fits = {}
        blocks = []
        self.page.CBTeachSaveCrop.clear()
        for (crop_key, variety_key), examples in sorted(by_crop_variety.items()):
            crop_display = examples[0].crop
            variety_display = examples[0].variety if variety_key else None
            label = (self.tr('{crop} - variety: {variety}').format(
                        crop=crop_display, variety=variety_display)
                     if variety_display else crop_display)
            if len(examples) < 2:
                blocks.append(self.tr(
                    '{label}: not enough selected examples to fit (need at least '
                    '2, got {n}).').format(label=label, n=len(examples)))
                continue
            base_model = crop_model_settings.effective_crop_model(
                self.db, crop_display, variety=variety_display)
            fitted_model, sse_before, sse_after = _fit_crop_model(base_model, examples)
            self._teach_fits[(crop_key, variety_key)] = (
                crop_display, variety_display, fitted_model)
            self.page.CBTeachSaveCrop.addItem(label, (crop_key, variety_key))
            used = ', '.join('{} {}'.format(ex.field_name, ex.year) for ex in examples)
            blocks.append(self.tr(
                '{label} - fitted from {n} field/year(s): {used}\n'
                '  Potential yield: {py0:.1f} -> {py1:.1f} t/ha\n'
                '  Ky-N: {kyn0:.2f} -> {kyn1:.2f}\n'
                '  Min relative yield (N floor): {floor0:.2f} -> {floor1:.2f}\n'
                '  Fit error (sum of squared t/ha): {sse0:.1f} -> {sse1:.1f}'
            ).format(label=label, n=len(examples), used=used,
                    py0=base_model.potential_yield_t_ha, py1=fitted_model.potential_yield_t_ha,
                    kyn0=base_model.ky_nitrogen, kyn1=fitted_model.ky_nitrogen,
                    floor0=base_model.min_relative_yield_nitrogen,
                    floor1=fitted_model.min_relative_yield_nitrogen,
                    sse0=sse_before, sse1=sse_after))
        self.page.TETeachResults.setPlainText('\n\n'.join(blocks))
        self.page.LTeachSaveStatus.setText('')

    def _save_teach_fit(self):
        """"Save this fit" - persists the currently-selected (crop,
        variety) fit (see CBTeachSaveCrop) via the existing
        support_scripts/crop_model_settings.save_overrides mechanism - the
        same crop- or variety-level save path "Crop model settings"'s own
        "Save" already uses, so a fitted value round-trips through that
        dialog exactly like a manually-typed one would."""
        key = self.page.CBTeachSaveCrop.currentData()
        if key is None or key not in self._teach_fits:
            report_warning(self.tr('Train at least one crop first.'))
            return
        crop_display, variety_display, fitted_model = self._teach_fits[key]
        crop_model_settings.save_overrides(
            self.db, crop_display, variety_display or '',
            potential_yield_t_ha=fitted_model.potential_yield_t_ha,
            ky_nitrogen=fitted_model.ky_nitrogen,
            min_relative_yield_nitrogen=fitted_model.min_relative_yield_nitrogen)
        if variety_display:
            self.page.LTeachSaveStatus.setText(self.tr(
                'Saved - every field using "{crop}" variety "{variety}" will use '
                'these fitted settings from now on.'
            ).format(crop=crop_display, variety=variety_display))
            report_success(self.tr(
                'Fitted crop model settings saved for {crop} / {variety}.'
            ).format(crop=crop_display, variety=variety_display))
        else:
            self.page.LTeachSaveStatus.setText(self.tr(
                'Saved - every field using "{crop}" will use these fitted settings from '
                'now on.').format(crop=crop_display))
            report_success(self.tr(
                'Fitted crop model settings saved for {crop}.').format(crop=crop_display))
