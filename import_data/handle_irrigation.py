from psycopg2 import sql as pgsql
from datetime import datetime
# Import the code for the dialog
from ..widgets.import_irrigation_dialog import ImportIrrigationDialog
from ..support_scripts.rain_dancer import MyRainDancer
from ..support_scripts.__init__ import TR
from ..database_scripts import weather_store
from ..support_scripts.notifier import report_warning
__author__ = 'Axel Horteborn'


class IrrigationHandler:
    def __init__(self, parent_widget):
        """A widget that enables the possibility to insert data from a text
        file into a shapefile"""
        self.parent = parent_widget
        self.db = parent_widget.db
        translate = TR('IrrigationHandler')
        self.tr = translate.tr
        self.col_types = None
        self.add_to_Param_row_count = 0
        self.params_to_evaluate = []
        self.combo = []
        self.col_types = []
        self.col_names = []
        # Create the dialog (after translation) and keep reference
        #self.ISD = ImportShpDialog()
        self.client_id = 0
        self.user_name = ''
        self.password = ''  # nosec B105
        self.IIR = ImportIrrigationDialog()

    def run(self):
        self.IIR.show()
        self.IIR.PBCreateYear.clicked.connect(self.create_grid_year)
        self.IIR.PBGetData.clicked.connect(self.get_grid_data)
        self.IIR.exec()

    def _connect(self):
        self.client_id = self.IIR.LEClientId.text()
        self.user_name = self.IIR.LEUserName.text()
        self.password = self.IIR.LEPassword.text()
        self.dancer = MyRainDancer(client=self.client_id,
                                   username=self.user_name,
                                   password=self.password)

    def create_grid_year(self):
        """Creates a 2x2 grid over all fields"""
        year = self.IIR.DECreateYear.text()
        tbl_id = pgsql.Identifier(f"irrigation_{year}")
        pkey_id = pgsql.Identifier(f"p_key_irrigation{year}")
        self.db.execute_sql(
            pgsql.SQL(
                "CREATE TABLE weather.{tbl} (field_row_id serial,"
                " polygon geometry, irrigation_mm double precision)"
            ).format(tbl=tbl_id))
        fields = self.db.execute_and_return(
            "SELECT field_name, st_astext(polygon) FROM fields")
        for field_name, polygon in fields:
            query = pgsql.SQL(
                "WITH first AS ("
                " SELECT (st_dump(makegrid_2d(st_geomfromtext(%s, 4326), 2, 2))).geom AS grid)"
                " INSERT INTO weather.{tbl} (polygon, irrigation_mm)"
                " SELECT grid, 0 FROM first"
                " WHERE st_intersects(grid, st_geomfromtext(%s, 4326))"
            ).format(tbl=tbl_id)
            self.db.execute_sql(query, params=(polygon, polygon))
        self.db.execute_sql(
            pgsql.SQL("ALTER TABLE weather.{tbl} ADD CONSTRAINT {pkey} PRIMARY KEY (field_row_id)").format(
                tbl=tbl_id, pkey=pkey_id))

    def get_grid_data(self):
        """Fetches every Raindancer operation and stores the ones that
        finished inside the selected date range.

        Each operation becomes one row per field it touches in
        ``weather.irrigation_events_<year>`` (see
        database_scripts/weather_store.py): its real line, start/end time,
        left/right working width and machine, clipped to the field. That's
        what database_scripts/crop_simulation.py's per-cell stress map
        reads. Raindancer returns the whole history in one call, and each
        operation is keyed on its own id, so fetching an overlapping range
        again updates rows instead of double-counting them.

        A run that wasn't on file before is also added to that year's
        2x2 m grid (``weather.irrigation_<year>``, "Create irrigation
        year" - what database_scripts/mean_analyse.py's per-year analysis
        reads), if the grid exists.
        """
        from_date = datetime.strptime(self.IIR.CWFrom.selectedDate().toString("yyyy-MM-dd"), '%Y-%m-%d').date()
        to_date = datetime.strptime(self.IIR.CWTo.selectedDate().toString("yyyy-MM-dd"), '%Y-%m-%d').date()
        if from_date >= to_date:
            report_warning(self.tr(
                                        'The "to date" must be larger than the "from date"'))
            return
        if not hasattr(self, 'dancer'):
            self._connect()
        operations = self.dancer.get_operation_data()
        if operations == 'Failed':
            report_warning(self.tr("Wasn't able to fetch data from raindancer.\nAre you sure that id, username and password was correct?"))
            return
        return self.store_operations(operations, from_date, to_date)

    def store_operations(self, operations, from_date=None, to_date=None):
        """Stores Raindancer ``operations`` (the API's ``data`` list) whose
        finish date lies in ``[from_date, to_date]`` (both optional).

        Returns
        -------
        dict
            ``stored`` (runs that touched a field), ``new`` (of those, not
            on file before) and ``outside_fields`` (runs touching no field).
        """
        summary = {'stored': 0, 'new': 0, 'outside_fields': 0}
        for operation in operations:
            run = weather_store.parse_raindancer_operation(operation)
            if run is None:
                continue
            if from_date is not None and run['date_'] < from_date:
                continue
            if to_date is not None and run['date_'] > to_date:
                continue
            fields, is_new = weather_store.store_irrigation_run(self.db, run)
            if not fields:
                summary['outside_fields'] += 1
                continue
            summary['stored'] += 1
            if is_new:
                summary['new'] += 1
                weather_store.add_run_to_grid(self.db, run)
        return summary
