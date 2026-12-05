import hashlib
from qgis.PyQt.QtWidgets import QMessageBox, QListWidgetItem, QInputDialog
from qgis.PyQt.QtCore import Qt
import psycopg2
from psycopg2.errors import UndefinedTable
from psycopg2 import sql as pgsql
import pytest
from unittest.mock import patch, MagicMock, call

from geodatafarm.database_scripts.db import DB
from geodatafarm.database_scripts.table_managment import TableManagement
from geodatafarm.support_scripts.qt_data import _check_state

@pytest.fixture
def db():
    return DB(test_mode=True)


@patch('geodatafarm.database_scripts.db.time.sleep')
def test_execute_and_return_retries_once_after_a_stale_connection(mock_sleep, db):
    # Reproduces the real-world report: right after the machine wakes from
    # sleep, or a brief network drop, a connection sitting in the pool can
    # look fine but actually be dead - the first real use of it raises
    # psycopg2.OperationalError ("server closed the connection
    # unexpectedly"). Rather than failing outright, this discards the
    # stale connection, waits _RECONNECT_DELAY_SECONDS, and tries once
    # more with a fresh one before giving up.
    stale_conn = MagicMock()
    stale_cursor = MagicMock()
    stale_cursor.execute.side_effect = psycopg2.OperationalError(
        'server closed the connection unexpectedly')
    stale_conn.cursor.return_value = stale_cursor

    fresh_conn = MagicMock()
    fresh_cursor = MagicMock()
    fresh_cursor.fetchall.return_value = [[1]]
    fresh_conn.cursor.return_value = fresh_cursor

    db._connect = MagicMock(side_effect=[stale_conn, fresh_conn])
    db.pool = MagicMock()

    result = db.execute_and_return('SELECT 1')

    assert result == [[1]]
    assert db._connect.call_count == 2
    mock_sleep.assert_called_once_with(db._RECONNECT_DELAY_SECONDS)
    db.pool.putconn.assert_any_call(stale_conn, close=True)
    db.pool.putconn.assert_any_call(fresh_conn)


@patch('geodatafarm.database_scripts.db.time.sleep')
def test_execute_and_return_does_not_retry_a_real_query_error(mock_sleep, db):
    # A genuine SQL problem (bad syntax, wrong table, wrong types...) can
    # never be fixed by trying again - only a connection-level failure
    # (psycopg2.OperationalError) gets the reconnect-and-retry treatment.
    conn = MagicMock()
    cursor = MagicMock()
    cursor.execute.side_effect = UndefinedTable('relation does not exist')
    conn.cursor.return_value = cursor

    db._connect = MagicMock(return_value=conn)
    db.pool = MagicMock()

    result = db.execute_and_return('SELECT 1 FROM non_existing_table', return_failure=True)

    assert result[0] is False
    assert isinstance(result[2], UndefinedTable)
    assert db._connect.call_count == 1
    mock_sleep.assert_not_called()
    db.pool.putconn.assert_called_once_with(conn)

@patch('geodatafarm.database_scripts.db.QMessageBox')
def test_check_table_exists_table_not_exists(mock_QMessageBox, db):
    # Arrange
    db.execute_and_return = MagicMock(return_value=[[0]])

    # Act
    result = db.check_table_exists('non_existing_table', 'public')

    # Assert
    db.execute_and_return.assert_called_once()
    assert result == False

@patch('geodatafarm.database_scripts.db.QMessageBox')
def test_check_table_exists_table_exists_no_replace(mock_QMessageBox, db):
    # Arrange
    db.execute_and_return = MagicMock(return_value=[[1]])
    mock_QMessageBox().question.return_value = mock_QMessageBox.No

    # Act
    result = db.check_table_exists('existing_table', 'public')

    # Assert
    db.execute_and_return.assert_called_once()
    mock_QMessageBox().question.assert_called_once()
    assert result is True

@patch('geodatafarm.database_scripts.db.QMessageBox')
def test_check_table_exists_table_exists_replace(mock_QMessageBox, db):
    # Arrange
    db.execute_and_return = MagicMock(return_value=[[1]])
    db.execute_sql = MagicMock()
    mock_QMessageBox().question.return_value = mock_QMessageBox.Yes

    # Act
    result = db.check_table_exists('existing_table', 'public')

    # Assert
    # Called twice: the initial "does the table exist" check, then
    # check_table_exists's own follow-up check for whether the schema has
    # a .manual table to fold into the replace query (see db.py) - the mock
    # returns [[1]] for both, so that follow-up resolves "yes" here too.
    assert db.execute_and_return.call_count == 2
    mock_QMessageBox().question.assert_called_once()
    db.execute_sql.assert_called()
    assert result == False

@patch('geodatafarm.database_scripts.db.QMessageBox')
def test_check_table_exists_no_ask_replace(mock_QMessageBox, db):
    # Arrange
    db.execute_and_return = MagicMock(return_value=[[1]])
    mock_QMessageBox().question.return_value = mock_QMessageBox.No

    # Act
    result = db.check_table_exists('existing_table', 'public', ask_replace=True)

    # Assert
    db.execute_and_return.assert_called_once()
    assert result == True

@patch('geodatafarm.database_scripts.db.QMessageBox')
def test_execute_and_return_no_connection(mock_QMessageBox, db):
    # Arrange
    db._connect = MagicMock(return_value=False)
    mock_QMessageBox.information = mock_QMessageBox.ok

    # Act
    result = db.execute_and_return('SELECT 1', suppress_message=True)

    assert result == 'There was no connection established'

@patch('geodatafarm.database_scripts.db.QMessageBox')
def test_execute_and_return_exception(mock_QMessageBox, db):
    # Arrange
    # Remove the mock for db._connect to connect to the real server
    db.dbuser = 'pytest_user'
    db.dbpass = hashlib.sha256('pytest_pass'.encode()).hexdigest()
    db.dbname = 'pytest_farm'
    db.test_mode = True
    db.set_conn(set_farm_name=False)

    # Act
    result = db.execute_and_return('SELECT 1 from non_existing_table', return_failure=True)

    # Assert
    assert isinstance(result[2], UndefinedTable)

def test_get_indexes_handles_non_ascii_index_names(db):
    # A table merged/renamed from one named with å/ä/ö keeps its old index
    # names - get_indexes crashed with UnicodeEncodeError on those, which
    # broke "Run analysis" for the field.
    db.dbuser = 'pytest_user'
    db.dbpass = hashlib.sha256('pytest_pass'.encode()).hexdigest()
    db.dbname = 'pytest_farm'
    db.test_mode = True
    db.set_conn(set_farm_name=False)
    db.execute_sql("DROP TABLE IF EXISTS weather.zz_index_name_test")
    db.execute_sql("CREATE TABLE weather.zz_index_name_test (yield double precision)")
    db.execute_sql('CREATE INDEX "yield_värnhem_öster_idx" ON weather.zz_index_name_test (yield)')

    try:
        indexes = db.get_indexes('zz_index_name_test', 'weather')
    finally:
        db.execute_sql("DROP TABLE IF EXISTS weather.zz_index_name_test")

    assert [i['index_name'] for i in indexes.values()] == ['yield_värnhem_öster_idx']
    assert indexes[0]['tbl_name'] == 'zz_index_name_test'


@pytest.fixture
def table_management(db):
    parent = MagicMock()
    parent.db = db
    parent.dock_widget = MagicMock()
    parent.test_mode = True
    return TableManagement(parent)

def test_table_management_init(table_management):
    assert table_management.db is not None
    assert table_management.dock_widget is not None

def test_table_management_run(table_management):
    table_management.TMD.show = MagicMock()
    table_management.TMD.exec_ = MagicMock()
    table_management.run()
    table_management.TMD.show.assert_called_once()

def test_table_management_merge_tbls(table_management):
    table_management.items_in_table = [MagicMock(checkState=MagicMock(return_value=2), text=MagicMock(return_value='schema.table1')),
                                       MagicMock(checkState=MagicMock(return_value=2), text=MagicMock(return_value='schema.table2'))]
    table_management.TMD.LEName.text = MagicMock(return_value='new_table')
    table_management.TMD.CBDataType.currentText = MagicMock(return_value='plant')
    table_management.db.get_tables_in_db = MagicMock(return_value=[])
    table_management.db.execute_sql = MagicMock()
    table_management.db.update_row_id = MagicMock()
    table_management.db.create_indexes = MagicMock()
    table_management.update_table_list = MagicMock()

    table_management.merge_tbls()

    table_management.db.execute_sql.assert_called()
    table_management.db.update_row_id.assert_called_once_with('plant', 'new_table')
    table_management.db.create_indexes.assert_called_once_with('new_table', [], 'plant')
    table_management.update_table_list.assert_called_once()

def test_table_management_check_multiple(table_management):
    table_management.items_in_table = [MagicMock(checkState=MagicMock(return_value=2), text=MagicMock(return_value='schema.table'))]
    result, table = table_management.check_multiple()
    assert result == True
    assert table == 'schema.table'

def test_table_management_retrieve_params(table_management):
    table_management.check_multiple = MagicMock(return_value=(True, 'schema.table'))
    table_management.db.get_indexes = MagicMock(return_value={0: {'index_col': 'col1'}})
    table_management.db.get_all_columns = MagicMock(return_value=(['col1', 'col2']))
    table_management.TMD.SAParams.findItems = MagicMock(return_value=[])

    table_management.retrieve_params()

    assert table_management.params_in_list == 2

def test_table_management_save_table(table_management):
    table_management.current_table = 'table'
    table_management.current_schema = 'schema'
    table_management.params_in_table = [QListWidgetItem('col1'), QListWidgetItem('col2')]
    table_management.params_in_table[0].setCheckState(_check_state('Checked'))
    table_management.params_in_table[1].setCheckState(_check_state('Unchecked'))
    table_management.db.get_indexes = MagicMock(return_value={0: {'index_col': 'col2'}})
    table_management.db.execute_sql = MagicMock()

    table_management.save_table()

    table_management.db.execute_sql.assert_any_call(
        pgsql.SQL("CREATE INDEX {idx} ON {schema}.{tbl} USING btree({col})").format(
            idx=pgsql.Identifier("col1_schema_table"),
            schema=pgsql.Identifier("schema"),
            tbl=pgsql.Identifier("table"),
            col=pgsql.Identifier("col1")))
    table_management.db.execute_sql.assert_any_call(
        pgsql.SQL("DROP INDEX IF EXISTS {schema}.{idx}").format(
            schema=pgsql.Identifier("schema"),
            idx=pgsql.Identifier("col2_schema_table")))

@patch('geodatafarm.database_scripts.db.QInputDialog')
def test_table_management_edit_tbl_name(mock_QInputDialog, table_management):
    table_management.items_in_table = [MagicMock(checkState=MagicMock(return_value=2), text=MagicMock(return_value='schema.table'))]
    table_management.db.execute_sql = MagicMock()
    table_management.update_table_list = MagicMock()
    QInputDialog.getText = MagicMock(return_value=('new_table', True))

    table_management.edit_tbl_name()

    table_management.db.execute_sql.assert_any_call(
        pgsql.SQL("ALTER TABLE {schema}.{old} RENAME TO {new}").format(
            schema=pgsql.Identifier("schema"),
            old=pgsql.Identifier("table"),
            new=pgsql.Identifier("new_table")))
    table_management.db.execute_sql.assert_any_call(
        pgsql.SQL("UPDATE {schema}.manual SET table_ = %s WHERE table_ = %s").format(
            schema=pgsql.Identifier("schema")),
        params=("new_table", "table"))
    table_management.update_table_list.assert_called_once()

def test_table_management_edit_param_name(table_management):
    table_management.current_table = 'table'
    table_management.current_schema = 'schema'
    table_management.params_in_table = [MagicMock(text=MagicMock(return_value='col1'), checkState=MagicMock(return_value=2))]
    table_management.items_in_table = [MagicMock(text=MagicMock(return_value='schema.table'), checkState=MagicMock(return_value=2))]
    table_management.db.execute_sql = MagicMock()
    table_management.db.execute_and_return = MagicMock(return_value=[['tbl', 'index_idx', 'col1', 'schema']])
    table_management.db.get_indexes("table", "schema")
    QInputDialog.getText = MagicMock(return_value=('new_col', True))

    table_management.edit_param_name()

    table_management.db.execute_sql.assert_any_call(
        pgsql.SQL("ALTER TABLE {schema}.{tbl} RENAME {old_col} TO {new_col}").format(
            schema=pgsql.Identifier("schema"),
            tbl=pgsql.Identifier("table"),
            old_col=pgsql.Identifier("col1"),
            new_col=pgsql.Identifier("new_col")))
    table_management.db.execute_sql.assert_any_call(
        pgsql.SQL("ALTER INDEX {schema}.{old_idx} RENAME TO {new_idx}").format(
            schema=pgsql.Identifier("schema"),
            old_idx=pgsql.Identifier("col1_schema_table"),
            new_idx=pgsql.Identifier("new_col_schema_table")))

def test_table_management_update_table_list(table_management):
    table_management.parent.populate.get_lw_list = MagicMock(return_value=[(MagicMock(), 'schema')])
    table_management.db.get_tables_in_db = MagicMock(return_value=['table'])
    table_management.TMD.SATables.findItems = MagicMock(return_value=[])

    table_management.update_table_list()

    assert table_management.tables_in_db == 1

def test_table_management_remove_table_from_db(table_management):
    table_management.tables_in_db = 1
    mock_item = QListWidgetItem()
    mock_item.checkState = MagicMock(return_value=2)
    mock_item.text = MagicMock(return_value='schema.table')
    table_management.items_in_table = [mock_item]
    table_management.db.remove_table = MagicMock()
    table_management.TMD.SATables.findItems = MagicMock(return_value=[])

    table_management.remove_table_from_db()

    table_management.db.remove_table.assert_called_once_with('schema.table')
    assert table_management.tables_in_db == 0

def test_table_management_make_rows(table_management):
    table_management.check_multiple = MagicMock(return_value=(True, 'schema.table'))
    table_management.db.execute_and_return = MagicMock(return_value=[[1, 1, 1], [2, 1, 2]])
    table_management.parent.tsk_mngr.addTask = MagicMock()

    table_management.make_rows()

    table_management.parent.tsk_mngr.addTask.assert_called_once()

def test_table_management_split_rows(table_management):
    table_management.check_multiple = MagicMock(return_value=(True, 'harvest.table'))
    table_management.TMD.CBSplitYield.isChecked = MagicMock(return_value=True)
    table_management.TMD.CBColumns.currentText = MagicMock(return_value='yield_col')
    mock = MagicMock()
    mock.side_effect = [[[1], [2]],[[1], [2]], [[2]], [['field_row_id'], ['test1']], [[4]]]
    table_management.db.execute_and_return = mock

    table_management.db.execute_sql = MagicMock()

    table_management.split_rows()

    table_management.db.execute_sql.assert_called()
    table_management.db.execute_sql.assert_any_call(
        pgsql.SQL("UPDATE {schema}.{tbl} SET {col} = {col} / %s").format(
            schema=pgsql.Identifier("harvest"),
            tbl=pgsql.Identifier("table"),
            col=pgsql.Identifier("yield_col")),
        params=(2,))

def test_table_management_update_column_list(table_management):
    table_management.check_multiple = MagicMock(return_value=(True, 'schema.table'))
    table_management.db.get_all_columns = MagicMock(return_value=(['col1', 'col2']))
    table_management.TMD.CBColumns.clear = MagicMock()
    table_management.TMD.CBColumns.addItem = MagicMock()

    table_management.update_column_list()

    table_management.TMD.CBColumns.clear.assert_called_once()
    table_management.TMD.CBColumns.addItem.assert_any_call('col1')
    table_management.TMD.CBColumns.addItem.assert_any_call('col2')
