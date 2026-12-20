from typing import TYPE_CHECKING, Self
if TYPE_CHECKING:
    import geodatafarm.GeoDataFarm
    import geodatafarm.database_scripts.db
    import psycopg2.extras
    import qgis._core
    import qgis.core.additions.qgstaskwrapper
from qgis.core import QgsProject, QgsVectorLayer, QgsTask
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QMessageBox, QListWidgetItem, QApplication, QInputDialog
from psycopg2 import IntegrityError, sql as pgsql

# Qt5/Qt6 compat: ensure the unscoped Yes/No aliases exist as attributes
if not hasattr(QMessageBox, 'Yes'):
    setattr(QMessageBox, 'Yes', QMessageBox.StandardButton.Yes)
    setattr(QMessageBox, 'No', QMessageBox.StandardButton.No)
from ..widgets.add_field import AddFieldFileDialog
from .notifier import report_warning, report_error, report_info
from ..support_scripts.create_layer import set_label, add_background, set_zoom
from ..support_scripts.__init__ import TR, PluginRunner
try:
    from ..core import field_archive
except ImportError:  # imported as a top-level package (tests, tools)
    from core import field_archive
from ..support_scripts.qt_data import _check_state, _item_flag
import traceback
import time
#import pydevd
#pydevd.settrace('localhost', port=53100, stdoutToServer=True, stderrToServer=True)


def add_fields_2_canvas(task: "qgis.core.additions.qgstaskwrapper.QgsTaskWrapper", 
                        db: "geodatafarm.database_scripts.db.DB", 
                        fields_db: "list[psycopg2.extras.DictRow[str]]", 
                        defined_field: str, 
                        sources: list[str]) -> "list[bool|list[qgis._core.QgsVectorLayer]]":
    """A function that adds fields that are not added previously.

    Parameters
    ----------
    task: QgsTask
        a QgsTask to run the function in
    db: DB
        A database connection
    fields_db: list
        list of the names of all fields in the database
    defined_field: str
        the last added field name
    sources: list
        list of source names

    Returns
    -------
    list
        If all went ok:
            [True, list of layers]
        Else:
            [False, exception, traceback]
    """
    try:
        layers = []
        for i, field in enumerate(fields_db):
            task.setProgress(i / len(fields_db) * 100)
            field = field[0]
            if defined_field != '':
                if field != defined_field:
                    continue
            for source in sources:
                if str(field).lower() in source.lower():
                    continue
            safe_field = field.replace("'", "''")
            layer = db.add_postgis_layer('fields', 'polygon', 'public',
                                       extra_name=field + '_',
                                       filter_text=f"field_name='{safe_field}'")
            set_label(layer, 'field_name')
            layers.append(layer)
        return [True, layers]
    except Exception as e:
        return [False, e, traceback.format_exc()]


class AddField:
    def __init__(self: Self, parent_widget: "geodatafarm.GeoDataFarm.GeoDataFarm") -> None:
        """This class handle the creation of Fields. This class is also imported
        in the MeanAnalyse class.

        Parameters
        ----------
        parent_widget: GeoDataFarm
        """
        self.iface = parent_widget.iface
        self.tsk_mngr = parent_widget.tsk_mngr
        self.db = parent_widget.db
        translate = TR('AddField')
        self.tr = translate.tr
        self.dock_widget = parent_widget.dock_widget
        self.parent = parent_widget
        self.AFD = AddFieldFileDialog()
        self.field = None
        self.defined_field = ''

    def run(self):
        """Presents the sub widget AddField and connects the different
        buttons to their function"""
        self.AFD.show()
        self.AFD.PBSelectExtent.clicked.connect(self.clicked_define_field)
        self.AFD.PBSave.clicked.connect(self.save)
        self.AFD.PBHelp.clicked.connect(self.help)
        self.AFD.PBQuit.clicked.connect(self.quit)
        self.AFD.exec()
        self.parent.populate.reload_fields()

    def set_widget_connections(self: Self) -> None:
        """Function that sets the main widget connections."""
        self.parent.dock_widget.PBAddField.clicked.connect(self.run)
        self.parent.dock_widget.PBRemoveField.clicked.connect(self.remove_field)
        self.parent.dock_widget.PBViewFields.clicked.connect(self.view_fields)
        self.parent.dock_widget.PBArchiveField.clicked.connect(lambda: self.archive_fields())
        # a lambda: clicked passes checked=False, which would land in ``name``
        self.parent.dock_widget.PBArchivedFields.clicked.connect(lambda: self.show_archived())

    def _checked_fields(self: Self) -> list:
        lw = self.parent.dock_widget.LWFields
        return [lw.item(i).text() for i in range(lw.count())
                if lw.item(i).checkState() == _check_state('Checked')]

    def archive_fields(self: Self) -> list:
        """Archives the ticked fields: fields no longer farmed keep their
        journal and data sets but leave the field lists (and the web site's
        map and crop rotation) - core/field_archive.py. Returns the names
        archived."""
        names = self._checked_fields()
        if not names:
            if not self.parent.test_mode:
                report_warning(self.tr('Tick the fields to archive in the list.'))
            return []
        if not self.parent.test_mode:
            res = QMessageBox.question(
                None, self.tr('Question'),
                self.tr('Archive {names}? Their data stays, and they can be brought '
                        'back under "Archived fields".').format(names=', '.join(names)),
                QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No)
            if res == QMessageBox.StandardButton.No:
                return []
        runner = PluginRunner(self.db)
        for name in names:
            field_archive.archive(runner, name, getattr(self.db, 'dbuser', '') or '')
        self.parent.populate.reload_fields()
        return names

    def show_archived(self: Self, name: str = None) -> str:
        """Lists the archived fields and brings the chosen one back to the
        field lists. ``name`` skips the dialog (tests). Returns the name
        restored, or ''."""
        runner = PluginRunner(self.db)
        archived = sorted(field_archive.archived(runner), key=str.casefold)
        if name is None:
            if not archived:
                QMessageBox.information(None, self.tr('Archived fields'),
                                        self.tr('No field is archived.'))
                return ''
            name, ok = QInputDialog.getItem(
                None, self.tr('Archived fields'),
                self.tr('Bring a field back to the field lists:'), archived, 0, False)
            if not ok:
                return ''
        if name not in archived:
            return ''
        field_archive.restore(runner, name)
        self.parent.populate.reload_fields()
        return name

    def clicked_define_field(self: Self, ignore_name: bool=True) -> None:
        """Creates an empty polygon that's define a field"""
        if ignore_name:
            self.field = QgsVectorLayer("Polygon?crs=epsg:4326", 'Search area',
                                        "memory")
        else:
            name = self.AFD.LEFieldName.text()
            if len(name) == 0:
                if self.parent.test_mode:
                    return False
                else:
                    report_warning(self.tr('Field name must be filled in.'))
                    return
            self.field = QgsVectorLayer("Polygon?crs=epsg:4326", name, "memory")

        add_background()
        set_zoom(self.parent.iface, 2)
        self.field.startEditing()
        self.iface.actionAddFeature().trigger()
        QgsProject.instance().addMapLayer(self.field)

    def remove_field(self: Self) -> None:
        """Removes a field that the user wants, a check that there are no
        data that is depended on is made."""
        j = -1
        for i in range(self.parent.dock_widget.LWFields.count()):
            j += 1
            item = self.parent.dock_widget.LWFields.item(j)
            if item.checkState() == 2:
                field_name = item.text()
                if not self.parent.test_mode:
                    qm = QMessageBox()
                    res = qm.question(None, self.tr('Question'),
                                    self.tr("Do you want to delete ") + str(field_name),
                                    qm.Yes, qm.No)
                    if res == qm.No:
                        continue
                field_names = []
                for tble_type in ['plant', 'ferti', 'spray', 'harvest', 'soil']:
                    field_names.extend(self.db.execute_and_return(
                        pgsql.SQL("SELECT field FROM {schema}.manual").format(
                            schema=pgsql.Identifier(tble_type))))
                sql = """SELECT table_name
               FROM   information_schema.tables 
               WHERE  table_schema = 'other'"""
                for tble_type in self.db.execute_and_return(sql):
                    tbl = tble_type[0]
                    field_names.extend(self.db.execute_and_return(
                        pgsql.SQL("SELECT field FROM other.{tbl}").format(
                            tbl=pgsql.Identifier(tbl))))
                stop_removing = False
                for row in field_names:
                    if row[0] == field_name:
                        if self.parent.test_mode:
                            return False
                        else:
                            report_warning(self.tr('There are data sets that are dependent on this field, '
                                                            'it cant be removed.'))
                            stop_removing = True
                if stop_removing:
                    continue
                res = self.db.execute_sql(
                    "DELETE FROM fields WHERE field_name = %s",
                    params=(field_name,), return_failure=True)
                if not isinstance(res, list) or not res[0]:
                    return False
                self.parent.dock_widget.LWFields.takeItem(j)
                j -= 1

    def view_fields(self: Self) -> None:
        """Add all fields that aren't displayed on the canvas,
        if no background map is loaded Google maps are loaded."""
        defined_field = self.defined_field
        if defined_field == '':
            add_background()
        sources = [layer.name().split('_')[0] for layer in QgsProject.instance().mapLayers().values()]
        fields_db = self.db.execute_and_return("select field_name from fields")
        # Archived fields (no longer farmed) stay off the map, as in the lists.
        archived = field_archive.archived(PluginRunner(self.db))
        fields_db = [row for row in fields_db or [] if row[0] not in archived]
        task = QgsTask.fromFunction('Adding fields to the canvas', add_fields_2_canvas, self.db, fields_db,
                                    defined_field, sources,
                                    on_finished=self.finish)
        self.tsk_mngr.addTask(task)

    def finish(self, result, values):
        """Produces either an error message telling what went wrong or adds the fields to canvas and zoom to the layers.

        Parameters
        ----------
        result: object
        values: list
            If all went ok:
                [True, list of layers]
            Else:
                [False, exception, traceback]
        """
        if values[0] is False:
            report_error(self.tr('Following error occurred: {m}\n\n Traceback: {t}'.format(m=values[1],
                                                                                                      t=values[2])), detail=str(values[1]))
            return
        for layer in values[-1]:
            QgsProject.instance().addMapLayer(layer)
        if self.defined_field == '':
            set_zoom(self.parent.iface, 1.1)
        self.defined_field = ''

    def quit(self):
        """Closes the widget."""
        self.AFD.PBSelectExtent.clicked.disconnect()
        self.AFD.PBSave.clicked.disconnect()
        self.AFD.PBHelp.clicked.disconnect()
        self.AFD.PBQuit.clicked.disconnect()
        self.AFD.done(0)

    def save(self: Self) -> bool:
        """Saves the field in the database"""
        try:
            self.iface.actionSaveActiveLayerEdits().trigger()
            self.iface.actionToggleEditing().trigger()
            feature = self.field.getFeature(1)
            QgsProject.instance().removeMapLayers([self.field.id()])
        except Exception:
            if self.parent.test_mode:
                return False
            else:
                report_warning(self.tr(
                    'No coordinates were found, did you mark the field on the canvas?'))
                return
        name = self.AFD.LEFieldName.text()
        if len(name) == 0:
            report_warning(self.tr('Field name must be filled in.'))
            return
        polygon = self._polygon_wkt(feature.geometry())
        if polygon is None:
            # fields.polygon only takes one POLYGON: an empty shape or a
            # two-click line used to reach the database and fail there
            if self.parent.test_mode:
                return False
            report_warning(self.tr(
                'The field must be an area with at least three corners. '
                'Mark the field on the canvas and finish it with a right click.'))
            return False
        sql = ("INSERT INTO fields (field_name, polygon)"
               " VALUES (%s, st_force2d(st_geomfromtext(%s, 4326)))")
        res = self.db.execute_sql(sql, params=(name, polygon), return_failure=True)
        if not res[0]:
            if self.parent.test_mode:
                return False
            elif res[1] is IntegrityError:
                report_warning(self.tr('Field name already exist, please select a new name'))
                return False
            else:
                report_error(str(res[2]), detail=str(res[2]))
                return False
        _name = QApplication.translate("qadashboard", name, None)
        item = QListWidgetItem(_name, self.dock_widget.LWFields)
        item.setFlags(item.flags() | _item_flag('ItemIsUserCheckable'))
        item.setCheckState(_check_state('Unchecked'))
        self.defined_field = name
        self.view_fields()
        return True

    @staticmethod
    def _polygon_wkt(geometry) -> str | None:
        """WKT of the drawn field if it is one polygon with an area, else
        None. A multi-polygon of a single part is taken as that part."""
        if geometry is None or geometry.isNull() or geometry.isEmpty():
            return None
        if geometry.isMultipart():
            parts = geometry.asGeometryCollection()
            if len(parts) != 1:
                return None
            geometry = parts[0]
        wkt = geometry.asWkt()
        if not wkt.upper().startswith('POLYGON') or geometry.area() <= 0:
            return None
        return wkt

    def help(self):
        """A function that gives some advice on how the function works for the user.
        """
        report_info(self.tr(
            'Here is where you add a field.\n'
            '1. Start with giving the field a name.\n'
            '2. Press "select extent" and switch to the QGIS window and zoom to your field.\n'
            '3. To mark your field, left click with the mouse in one corner of the field.\n'
            'then left click in all corners of the field then right click anywhere on the map.\n'
            '(There might be some errors while clicking the corners if the lines are crossing each other but in the end this does not matter if they does not do it in the end)\n'
            '4. Press "Save field" to store the field.\n'
            '5. When all fields are added press "Finished"'))
        return
