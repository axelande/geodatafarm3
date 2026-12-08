# Author Axel Hörteborn
"""Reads ISO 11783-10 TASKDATA (ISOXML + binary TLG/GRD files) into pandas
DataFrames, one per task. QGIS-free: shared by the plugin
(support_scripts/pyagriculture re-exports it) and the web site's import."""
from typing import Never, Self
from datetime import datetime, timedelta
import os
import time
from pathlib import Path

import numpy as np
import pandas as pd
import xml.etree.ElementTree as ET  # nosec B405
from ..naming import check_text  # noqa: F401 - kept for callers of this module
from .files import getfile_insensitive
from .sorting_utils import find_by_key
# grid.py needs geopandas; it is imported only when a TASKDATA has grids (GRD).
#from .cython_agri import read_static_binary_data, cython_read_dlvs

# ISO 11783-10 reserves 65534 (0xFFFE) as the "no value" placeholder for an
# unsigned WORD field. Some ISO-XML generators write this literal value on
# optional object-ID reference attributes (e.g. DPD@F, DPT@E) instead of
# omitting the attribute, meaning "no object is referenced" rather than a
# dangling/broken reference.
NO_VALUE_OBJECT_ID = '65534'

# A log value (DLV) with no name in the device description - typically a
# manufacturer's own (DDI DFFE/DFFF or E000-FFFF without a DPD). It keeps its
# slot while the binary file is read (a record's values point at their DLV by
# its position in the TLG xml) and is dropped from the result.
UNNAMED_PREFIX = '__unnamed_'

# Imperial display units (the terminal's setting, via the DVP) to metric:
# unit -> (metric unit, factor, offset), metric = value * factor + offset.
METRIC_UNITS = {
    'lb/ac': ('kg/ha', 1.1208511, 0.0),
    'lb/h': ('kg/h', 0.45359237, 0.0),
    'lb': ('kg', 0.45359237, 0.0),
    'ton/ac': ('t/ha', 2.2417023, 0.0),
    'ft': ('m', 0.3048, 0.0),
    'in': ('cm', 2.54, 0.0),
    'mph': ('km/h', 1.609344, 0.0),
    'ac': ('ha', 0.40468564, 0.0),
    'ac/h': ('ha/h', 0.40468564, 0.0),
    'gal': ('l', 3.7854118, 0.0),
    'gal/h': ('l/h', 3.7854118, 0.0),
    'gal/ac': ('l/ha', 9.3539597, 0.0),
    'F': ('°C', 5 / 9, -160 / 9),
    '°F': ('°C', 5 / 9, -160 / 9),
}


def _translate(text: str) -> str:
    """The client's translator, looked up at call time (see __init__)."""
    from . import translate
    return translate(text)


class PyAgriculture:
    def __init__(self: Self, path: str) -> None:
        self.path = path
        self.tr = _translate
        self.tasks = []
        self.task_dicts = {}
        self.task_infos = []
        self.dlvs = []
        self.dlv_idx = {}
        self.read_with_cython = False
        self.rename_columns_with_units = False
        self.start_date = datetime(year=1980, month=1, day=1)
        self.dt = None
        self.static_bytes = 0
        self.convert_field = False
        self.metric = True          # imperial display units -> metric (METRIC_UNITS)
        self._check_path_is_ok()

    def _check_path_is_ok(self: Self) -> None:
        if self.path[-1] not in ['/', '\\']:
            self.path += '/'
        path = getfile_insensitive(self.path + 'TaskData.xml')
        if not Path(path).is_file():
            print(self.path + 'TaskData.xml')
            raise FileNotFoundError(self.tr('The specified path does not contain a taskdata.xml file'))

    @staticmethod
    def _add_from_root_or_child(r_or_c: ET.Element, 
                                task_data_dict: dict) -> list:
        """
        Adds an element to the task_data_dict, initializing it if necessary.
        """
        if r_or_c.tag not in task_data_dict:
            task_data_dict[r_or_c.tag] = {}

        found_children = False
        element_id = r_or_c.attrib.get("A")
        if element_id:
            # Check if the element already exists
            if element_id not in task_data_dict[r_or_c.tag]:
                found_children = True
                task_data_dict[r_or_c.tag][element_id] = r_or_c.attrib
                task_data_dict[r_or_c.tag][element_id]['parent_tag'] = r_or_c.tag
                task_data_dict[r_or_c.tag][element_id]['parent_id'] = r_or_c.attrib.get("parent_id", None)
            else:
                # If the element already exists, skip adding it again
                return [task_data_dict, found_children]

        return [task_data_dict, found_children]

    def add_children(self: Self, task_data_dict: dict, 
                     root: ET.Element, parent_id: str = None) -> dict[str, dict[str, dict[str, str]]]:
        """Adds data from the XML schema to a dict, walking down the tags in the .xml file.
        Includes parent-child relationships."""
        # Ensure the root tag exists in the dictionary
        if root.tag not in task_data_dict:
            task_data_dict[root.tag] = {}

        # Handle elements with an "A" attribute
        if "A" in root.attrib:
            element_id = root.attrib["A"]
            if element_id in task_data_dict[root.tag]:
                # If the element already exists, convert it to a list if necessary
                if not isinstance(task_data_dict[root.tag][element_id], list):
                    task_data_dict[root.tag][element_id] = [task_data_dict[root.tag][element_id]]
                task_data_dict[root.tag][element_id].append(root.attrib)
            else:
                # Add the element as a single entry
                task_data_dict[root.tag][element_id] = root.attrib
        else:
            # Handle elements without an "A" attribute (e.g., PTN, TIM)
            if "" in task_data_dict[root.tag]:
                if not isinstance(task_data_dict[root.tag][""], list):
                    task_data_dict[root.tag][""] = [task_data_dict[root.tag][""]]
                task_data_dict[root.tag][""].append(root.attrib)
            else:
                task_data_dict[root.tag][""] = root.attrib

        # Add parent reference
        if parent_id:
            root.attrib["parent_id"] = parent_id

        # Add child references
        if "children" not in root.attrib:
            root.attrib["children"] = []

        # Recursively process child elements
        for child in root:
            # Add the current element as the parent of the child
            child.attrib["parent_id"] = root.attrib.get("A", "")
            # Add the child to the parent's "children" list
            root.attrib["children"].append(child.attrib.get("A", ""))
            task_data_dict = self.add_children(task_data_dict, child, 
                                               parent_id=root.attrib.get("A", "") if root.attrib.get("A", "") != "" else root.tag)

        return task_data_dict

    def _tlg_dict(self: Self, branch: ET.ElementTree) -> dict:
        """A TLG xml as a dict, plus its DLVs in file order ('DLV order'):
        a record in the binary file points at each value's DLV by that
        position, while tlg_dict['DLV'] groups the DLVs by DDI. The entries
        are the same dicts, so names and DVPs added later show in both."""
        root = branch.getroot()
        tlg_dict = self.add_children({}, root)
        tlg_dict['DLV order'] = [child.attrib for child in root if child.tag == 'DLV']
        return tlg_dict

    @staticmethod
    def _dlv_order(tlg_dict: dict) -> list:
        """The DLVs in file order (grouped by DDI for a dict built without it)."""
        if 'DLV order' in tlg_dict:
            return tlg_dict['DLV order']
        return [d for dlvs in tlg_dict['DLV'].values()
                for d in (dlvs if isinstance(dlvs, list) else [dlvs])]

    def get_structure(self: Self, tree: ET.Element, task_data_structure=None) -> dict:
        """Adds data from the xml schema to a dict, walking down the tags in the .xml file"""
        if task_data_structure is None:
            task_data_structure = {}
        for child in tree:
            if child.tag not in task_data_structure.keys():
                task_data_structure[child.tag] = []
            grand_child = self.get_structure(child, {})
            child.attrib["child"] = grand_child
            task_data_structure[child.tag].append(child.attrib)
        return task_data_structure

    def add_xfr_parts(self: Self, tree:ET.ElementTree) -> ET.ElementTree:
        for child in tree.getroot():
            if child.tag == 'XFR':
                child_data = ET.parse(getfile_insensitive(self.path + child.attrib["A"] + '.xml'))  # nosec B314 - user-chosen local ISO 11783 XML
                child_list = list(child_data.getroot())
                for sub in child_list:
                    tree.getroot().append(sub)
        return tree

    def gather_task_names(self: Self, 
                          continue_on_fail: bool=True) -> list:
        """Builds a list of all task names and associated file names from the taskdata file and all TLG/GRD files."""

        task_data_dict = {}
        task_names = []
        file_names = []
        tree = ET.parse(getfile_insensitive(self.path + 'TaskData.xml'))  # nosec B314 - user-chosen local ISO 11783 XML
        tree = self.add_xfr_parts(tree)
        self.task_dicts = self.add_children(task_data_dict, tree.getroot())
        task_structure = self.get_structure(tree.getroot())
        if 'TSK' in task_structure.keys():
            for i, tsk in enumerate(task_structure['TSK']):
                try:
                    # Handle all GRD entries
                    if 'GRD' in tsk['child'].keys():
                        for grd in tsk['child']['GRD']:
                            task_names.append(f'unknown - {tsk.get("B", tsk.get("A", "unknown"))}')
                            file_names.append(grd['G'])
                    # Handle all TLG entries
                    if 'TLG' in tsk['child'].keys():
                        equipment = 'unknown'
                        try:
                            equipment = self.task_dicts["DVC"][task_structure["TSK"][i]["child"]["CNN"][0]["C"]]["B"]
                        except Exception:  # nosec B110
                            pass
                        for tlg in tsk['child']['TLG']:
                            try:
                                file = getfile_insensitive(f'{self.path}{tlg["A"]}.xml')
                                branch = ET.parse(file)  # nosec B314 - user-chosen local ISO 11783 XML
                            except (FileNotFoundError, ET.ParseError):
                                if not continue_on_fail:
                                    raise FileNotFoundError(self.tr(f"The TLG file {tlg['A']}.xml was not found."))
                                else:
                                    continue
                            tlg_dict = self._tlg_dict(branch)
                            self.set_ptn_data(tlg_dict)
                            tlg_dict = self.combine_task_tlg_data(tlg_dict, task_data_dict)
                            self.task_infos.append(tlg_dict)
                            try:
                                tsk_key = list(task_data_dict['TSK'].keys())[i]
                                task_name = task_data_dict['TSK'][tsk_key].get('B', tsk_key)
                            except IndexError:
                                task_name = 'unknown'
                            task_names.append(f"{equipment}-{task_name}")
                            file_names.append(tlg['A'] + '.xml')
                except FileNotFoundError:
                    pass
        return task_names, file_names

    def gather_data(self: Self, qtask: str, 
                    only_tasks: list[str|Never|Never]=[], 
                    most_importants: list=['dry yield']) -> None:
        """Builds a tree of all information in the taskdata file and all TLG/GRD files."""
        reset_columns = False  # Resets all columns when the "most_important" have been used.
        task_data_dict = {}
        tree = ET.parse(getfile_insensitive(self.path + 'TASKDATA.xml'))  # nosec B314 - user-chosen local ISO 11783 XML
        tree = self.add_xfr_parts(tree)
        self.task_dicts = self.add_children(task_data_dict, tree.getroot())
        structure = self.get_structure(tree.getroot())
        if 'TSK' in self.task_dicts.keys():
            if 'GRD' in self.task_dicts.keys():
                from .grid import Grid
                grid_data = Grid(self.path + 'TASKDATA.xml')
            for i, tsk in enumerate(structure['TSK']):
                tsk_dfs = []  # Collect DataFrames for this TSK

                # Handle all GRD entries
                if 'GRD' in tsk['child'].keys():
                    tasked_run = set()
                    for grd in tsk['child']['GRD']:
                        g = grd
                        if g['G'] in tasked_run:
                            continue
                        tasked_run.add(g['G'])
                        if len(only_tasks) > 0 and g['G'] not in only_tasks:
                            continue
                        if not os.path.isfile(self.path + g['G'] + '.bin'):
                            continue
                        task_res = grid_data.read_grid_binary_file(
                            self.path + g['G'], float(g['A']), float(g['B']), float(g['C']),
                            float(g['D']), int(g['F']), int(g['E']), tsk,
                            treatment_zone_code=g.get('J', 0), 
                            vpns=self.task_dicts.get('VPN'), qtask=qtask
                        )
                        if task_res is not None:
                            tsk_dfs.append(task_res)

                # Handle all TLG entries
                if 'TLG' in tsk['child'].keys():
                    for tlg in tsk['child']['TLG']:
                        try:
                            file = getfile_insensitive(self.path + tlg['A'] + '.xml')
                            branch = ET.parse(file)  # nosec B314 - user-chosen local ISO 11783 XML
                        except (FileNotFoundError, ET.ParseError):
                            continue
                        if len(only_tasks) > 0 and not tlg['A'] + '.xml' in only_tasks:
                            continue
                        self.dlvs = []
                        self.dlv_idx = {}
                        tlg_dict = self._tlg_dict(branch)
                        self.set_ptn_data(tlg_dict)
                        tlg_dict = self.combine_task_tlg_data(tlg_dict, task_data_dict)
                        self.task_infos.append(tlg_dict)
                        columns = self.get_tlg_columns(tlg_dict)
                        try:
                            tsk_key = list(task_data_dict['TSK'].keys())[i]
                            task_name = task_data_dict['TSK'][tsk_key].get('B', tsk_key)
                        except IndexError:
                            task_name = 'unknown'
                        if len(most_importants) == 0:
                            most_important = None
                        else:
                            most_important = most_importants[i] if i < len(most_importants) else most_importants[0]
                        path = self.path + tlg['A']
                        task_res = self.read_binaryfile(path, tlg_dict, columns,
                                                        most_important, task_name, reset_columns)
                        if task_res is not None:
                            tsk_dfs.append(task_res)

                if tsk_dfs:
                    # Merge all DataFrames for this TSK
                    tsk_dfs = [df.loc[:, ~df.columns.duplicated()].reset_index(drop=True) for df in tsk_dfs]
                    merged_df = pd.concat(tsk_dfs, ignore_index=True)
                    # pd.concat only keeps .attrs when every input's attrs are
                    # identical - a TSK backed by more than one TLG/GRD source
                    # (each with its own unit info) loses it here. Rebuild it
                    # explicitly from the sources instead of trusting concat.
                    # GRD sources never carry a 'task_name' (grid.py doesn't set
                    # one), so only set the key when a real name is found -
                    # leaving it unset (rather than '') preserves every caller's
                    # own attrs.get('task_name', <fallback>) default, some of
                    # which treat '' as a meaningful "nothing selected" value.
                    merged_task_name = next((df.attrs['task_name'] for df in tsk_dfs
                                            if df.attrs.get('task_name')), None)
                    if merged_task_name is not None:
                        merged_df.attrs['task_name'] = merged_task_name
                    merged_df.attrs['columns'] = list(merged_df.columns)
                    merged_unit_map = {}
                    for df in tsk_dfs:
                        merged_unit_map.update(self._unit_map(df))
                    merged_df.attrs['unit_map'] = merged_unit_map
                    self.tasks.append(merged_df)
                elif 'GRD' not in tsk['child'].keys() and 'TLG' not in tsk['child'].keys():
                    print('Only tasks with TLG or GRD data are supported')

                if qtask != "debug":
                    qtask.setProgress(float(i/len(list(self.task_dicts['TSK'].keys())) * 90)+10)
                    
        if self.convert_field:
            self.convert_yield_field()

    def set_ptn_data(self: Self, tlg_dict: dict) -> None:
        if 'PTN' not in tlg_dict.keys():
            raise BaseException(self.tr('Point data does not exist in all TLG files..'))
        dtypes = [('millisFromMidnight', np.dtype('uint32')),
                  ('days', np.dtype('uint16')),
                  ('pos north', np.dtype('int32')),
                  ('pos east', np.dtype('int32'))]
        static_bytes = 14
        if 'C' in tlg_dict['PTN'][''].keys():
            dtypes.append(('pos up', np.dtype('int32')))
            static_bytes += 4
        dtypes.append(('pos status', np.dtype('uint8')))
        static_bytes += 1
        if 'E' in tlg_dict['PTN'][''].keys():
            dtypes.append(('pdop', np.dtype('uint16')))
            static_bytes += 2
        if 'F' in tlg_dict['PTN'][''].keys():
            dtypes.append(('hdop', np.dtype('uint16')))
            static_bytes += 2
        if 'G' in tlg_dict['PTN'][''].keys():
            dtypes.append(('nr_sat', np.dtype('byte')))
            static_bytes += 1
        if 'H' in tlg_dict['PTN'][''].keys():
            dtypes.append(('GPS time', np.dtype('uint32')))
            static_bytes += 4
        if 'I' in tlg_dict['PTN'][''].keys():
            dtypes.append(('GPS date', np.dtype('uint16')))
            static_bytes += 2
        dtypes.append(('nr dlv', np.dtype('uint8')))
        static_bytes += 1
        self.dt = np.dtype(dtypes)
        self.static_bytes = static_bytes

    @staticmethod
    def get_tlg_columns(tlg_dict: dict[str, dict[str, dict[str, str]]]) -> list:
        columns = ['time_stamp', 'latitude', 'longitude']
        if 'C' in tlg_dict['PTN'][''].keys():
            columns.append('pos_up')
        columns.append('position_status')
        if 'E' in tlg_dict['PTN'][''].keys():
            columns.append('pdop')
        if 'F' in tlg_dict['PTN'][''].keys():
            columns.append('hdop')
        if 'G' in tlg_dict['PTN'][''].keys():
            columns.append('nr_sat')
        if 'H' in tlg_dict['PTN'][''].keys() and 'I' in tlg_dict['PTN'][''].keys():
            columns.append('GPS time')

        # One column per DLV, in file order: the binary records address their
        # values by that position. A DLV without a name keeps its slot as an
        # UNNAMED_PREFIX column (dropped after reading); a name used twice
        # (e.g. the work state of each section) gets _2, _3 ...
        seen = set(columns)
        for i, dlv in enumerate(PyAgriculture._dlv_order(tlg_dict)):
            name = check_text(dlv.get('Name') or '')
            if not name.strip('_'):
                name = f'{UNNAMED_PREFIX}{i}'
            unique, n = name, 1
            while unique in seen:
                n += 1
                unique = f'{name}_{n}'
            seen.add(unique)
            columns.append(unique)
        return columns

    @staticmethod
    def _unit_map(df: pd.DataFrame) -> dict[str, str]:
        """
        Converts one source frame's positional 'unit_row' (aligned by a running
        count of its own non-geometry columns) into a {column_name: unit} map.
        A name-keyed map survives pd.concat and column reordering, unlike the
        positional list, which is what makes it safe to merge the unit info of
        multiple TLG/GRD sources belonging to the same task.
        """
        unit_row = df.attrs.get('unit_row')
        if not unit_row:
            return {}
        pos = -1
        unit_map = {}
        for col in df.columns:
            if col in ('latitude', 'longitude', 'geometry'):
                continue
            pos += 1
            if pos < len(unit_row):
                unit_map[col] = unit_row[pos]
        return unit_map

    @staticmethod
    def _resolve_dvp(task_data_dict: dict[str, dict[str, dict[str, str]]],
                     dvp_id: str, parent_id: str, source_tag: str) -> dict | None:
        """
        Resolves an optional DeviceValuePresentationObjectId reference (DPD@F, DPT@E, ...)
        to its DVP entry. Returns None when no DVP is referenced, either because the
        attribute is absent or set to the ISO 11783 "no value" placeholder (NO_VALUE_OBJECT_ID).
        Raises KeyError if the reference is present but genuinely unresolvable.
        """
        if dvp_id is None or dvp_id == NO_VALUE_OBJECT_ID:
            return None
        if dvp_id not in task_data_dict['DVP']:
            raise KeyError(f"Key {dvp_id} is used in {source_tag}, however no matching DVP exists")
        dvp = task_data_dict['DVP'][dvp_id]
        if isinstance(dvp, list):
            for dvp_i in dvp:
                if dvp_i['parent_id'] == parent_id:
                    return dvp_i
            return dvp[0]
        return dvp

    @staticmethod
    def _add_device(task_data_dict: dict[str, dict[str, dict[str, str]]],
                    dlv_key: str, dlv_idx: int,
                    tlg_dict: dict[str, dict[str, dict[str, str]]],
                    pd_id: str, det_a: str) -> None:
        """
        Adds device information to the DLV entry, resolving names and units using DPD and DPT mappings.
        Ensures the correct DOR is used based on the DET's A value.
        """
        # Iterate through all DORs in the DET
        b, c, d = find_by_key(tlg_dict['DLV'], 'B', pd_id)
        for dor_key in task_data_dict['DET'][det_a]['children']:
            if dor_key in task_data_dict['DPD']:
                dpd_list = task_data_dict['DPD'][dor_key]
                
                if isinstance(dpd_list, list):
                    # Find the correct DPD where the PD ID matches
                    dpd = next((dpd for dpd in dpd_list if dpd['B'] == pd_id), None)
                else:
                    dpd = dpd_list if dpd_list['B'] == pd_id else None

                if dpd:
                    # Assign the name from the DPD entry
                    if 'E' in dpd.keys():
                        tlg_dict['DLV'][dlv_key][dlv_idx]['Name'] = dpd['E']
                    else:
                        tlg_dict['DLV'][dlv_key][dlv_idx]['Name'] = ''
                    # Check for DVP (Device Value Parameters) and assign scale, offset, and unit
                    dvp = PyAgriculture._resolve_dvp(task_data_dict, dpd.get('F'), dpd.get('parent_id'), 'DPD')
                    if dvp is not None:
                        tlg_dict['DLV'][dlv_key][dlv_idx]['DVP'] = {
                            'nr_decimals': dvp['D'],
                            'scale': dvp['C'],
                            'offset': dvp['B']
                        }
                        if 'E' in dvp.keys():
                            tlg_dict['DLV'][dlv_key][dlv_idx]['DVP']['unit'] = dvp['E']
                    else:
                        tlg_dict['DLV'][dlv_key][dlv_idx]['DVP'] = False
                    return  # Exit after finding the correct DPD

        # If no matching DPD is found, check DPT
        for dor_key in task_data_dict['DET'][det_a].keys():
            if dor_key in task_data_dict['DPT']:
                dpt_list = task_data_dict['DPT'][dor_key]
                if isinstance(dpt_list, list):
                    # Find the correct DPT where the PD ID matches
                    dpt = next((dpt for dpt in dpt_list if dpt['B'] == pd_id), None)
                else:
                    dpt = dpt_list if dpt_list['B'] == pd_id else None

                if dpt:
                    # Assign the name from the DPT entry
                    tlg_dict['DLV'][dlv_key][dlv_idx]['Name'] = dpt['D']
                    # Check for DVP and assign scale, offset, and unit
                    dvp = PyAgriculture._resolve_dvp(task_data_dict, dpt.get('E'), dpt.get('parent_id'), 'DPT')
                    if dvp is not None:
                        tlg_dict['DLV'][dlv_key][dlv_idx]['DVP'] = {
                            'nr_decimals': dvp['D'],
                            'scale': dvp['C'],
                            'offset': dvp['B']
                        }
                        if 'E' in dvp.keys():
                            tlg_dict['DLV'][dlv_key][dlv_idx]['DVP']['unit'] = dvp['E']
                    return  # Exit after finding the correct DPT

    def combine_task_tlg_data(self: Self, 
                              tlg_dict: dict[str, dict[str, dict[str, str]]], 
                              task_data_dict: dict[str, dict[str, dict[str, str]]]
                              ) -> dict[str, dict[str, dict[str, str]]]:
        for dlv_key, dlvs in tlg_dict['DLV'].items():
            if not isinstance(dlvs, list):
                tlg_dict['DLV'][dlv_key] = [dlvs]
                dlvs = [dlvs]
            for idx, dlv in enumerate(dlvs):
                # Obtains the DeviceElementIdRef (DET-ID)
                de_id = dlv['C']
                # Obtains the ProcessDataDDI (PDV B value)
                pd_id = dlv['A']
                if not isinstance(de_id, list):
                    dlv['DET'] = task_data_dict['DET'][de_id]
                    dlv['DET']['list'] = False
                else:
                    dlv['DET'] = {}
                    dlv['DET']['list'] = True
                    for i, de_i in enumerate(de_id):
                        dlv['DET'][i] = {}
                        dlv['DET'][i] = task_data_dict['DET'][de_i]
                self._add_device(task_data_dict, dlv_key, idx, tlg_dict, pd_id, de_id)
        return tlg_dict

    def _read_static_binary_python(self: Self, data_row: list, 
                                   read_point: int, binary_data: object, 
                                   tlg_dict: dict) -> list:
        nr_d = 3
        np_data = np.frombuffer(binary_data, self.dt, count=1, offset=read_point)
        millis_from_midnight = int(np_data[0][0])
        days = int(np_data[0][1])
        actual_time = self.start_date + timedelta(days=days, milliseconds=millis_from_midnight)
        data_row[0] = actual_time.strftime('%Y-%m-%dT%H:%M:%S')
        data_row[1] = np_data[0][2] * pow(10, -7)
        data_row[2] = np_data[0][3] * pow(10, -7)
        for key in tlg_dict['PTN'][''].keys():
            if key in ['C', 'D', 'E', 'F', 'G']:
                data_row[nr_d] = np_data[0][nr_d + 1]
                nr_d += 1
        if 'H' in tlg_dict['PTN'][''].keys() and 'I' in tlg_dict['PTN'][''].keys():
            millis_from_midnight = int(np_data[0][nr_d + 1])
            days = int(np_data[0][nr_d + 2])
            actual_time = self.start_date + timedelta(days=days, milliseconds=millis_from_midnight)
            data_row[nr_d] = actual_time.strftime('%Y-%m-%dT%H:%M:%S')
            nr_d += 2
        nr_dlvs = np_data[0][nr_d + 1]
        return [data_row, nr_dlvs, nr_d]

    def read_binaryfile(self: Self, file_path: str, 
                        tlg_dict: dict, 
                        df_columns: list, most_important: str,
                        task_name: str, reset_columns: bool
                        ) -> pd.DataFrame:
        with open(getfile_insensitive(file_path + '.bin'), 'rb') as fin:
            binary_data = fin.read()
        read_point = 0
        nr_columns = len(df_columns)
        to_tlg_df = []
        data_row = [None] * nr_columns
        unit_row = [None] * nr_columns
        dpd_ids = {}
        for dpd in self.task_dicts['DPD'].values():
            if isinstance(dpd, list):
                for dpd_i in dpd:
                    dpd_ids[f'{dpd_i["A"]}-{dpd_i["B"]}'] = dpd_i
            else:
                dpd_ids[f'{dpd["A"]}-{dpd["B"]}'] = dpd
        
        # Scale, offset and unit per DLV, in file order (the records' index).
        for item_i in self._dlv_order(tlg_dict):
            self.dlvs.append(self._presentation(item_i.get('DVP'), self.metric))

        while read_point < len(binary_data):
            # The first part of each "row" contains of static data, a timestamp and some satellite data.
            if self.read_with_cython:
                raise DeprecationWarning("Cython reading is removed")
            #    data_row, nr_dlvs, nr_static = read_static_binary_data(data_row, read_point, binary_data, tlg_dict,
            #                                                           self.dt, self.start_date)
            #    read_point += self.static_bytes
            #    read_point, data_row, unit_row = cython_read_dlvs(binary_data, read_point, nr_dlvs, nr_static, dpd_ids,
            #                                                self.task_dicts, unit_row, data_row, self.dlvs,
            #                                                self.dlv_idx)
            else:
                data_row, nr_dlvs, nr_static = self._read_static_binary_python(data_row, read_point, binary_data,
                                                                               tlg_dict)
                read_point += self.static_bytes
                read_point, data_row, unit_row = self.read_dlvs(binary_data, read_point, nr_dlvs, nr_static, 
                                                                unit_row, data_row, self.dlvs)

            if most_important is None:
                to_tlg_df.append(data_row[:])
                continue
            if data_row[df_columns.index(most_important)] is not None:
                to_tlg_df.append(data_row[:])
                if reset_columns:
                    data_row = [None] * nr_columns
                else:
                    data_row[df_columns.index(most_important)] = None
        if len(to_tlg_df) == 0:
            return None
        if self.rename_columns_with_units:
            for idx, col_name in enumerate(df_columns):
                if idx >= nr_static:
                    try:
                        df_columns[idx] = col_name + f" ({unit_row[idx-nr_static+1]})"
                        if unit_row[idx-nr_static-1] is None:
                            continue
                    except IndexError and KeyError:
                        pass
        df = pd.DataFrame(to_tlg_df, columns=df_columns)
        for i in range(nr_static - 3): #Exclude 1 + 2 for lat/lon
            unit_row.insert(i, '')
        # DLVs without a name only kept their slot while reading.
        unnamed = [c for c in df.columns if str(c).startswith(UNNAMED_PREFIX)]
        if unnamed:
            others = [c for c in df.columns if c not in ('latitude', 'longitude', 'geometry')]
            unit_row = [u for c, u in zip(others, unit_row) if c not in unnamed]
            df = df.drop(columns=unnamed)
            df_columns = list(df.columns)
        df.attrs['task_name'] = task_name
        df.attrs['columns'] = df_columns
        df.attrs['unit_row'] = unit_row

        return df

    @staticmethod
    def _presentation(dvp, metric: bool = True):
        """A DLV's DVP as read_dlvs uses it - offset, scale, decimals and unit,
        with an imperial display unit turned metric (METRIC_UNITS) - or False
        when the value is shown as logged."""
        if not dvp:
            return False
        decimals = int(dvp.get('nr_decimals') or 0)
        out = {'offset': float(dvp.get('offset') or 0), 'scale': float(dvp.get('scale') or 1),
               'decimals': decimals, 'factor': 1.0, 'add': 0.0}
        unit = dvp.get('unit')
        if unit:
            unit = unit.replace('�', '°')   # a degree sign in another encoding
        if metric and unit in METRIC_UNITS:
            unit, out['factor'], out['add'] = METRIC_UNITS[unit]
            out['decimals'] = max(decimals, 2)
        if unit:
            out['unit'] = unit
        return out

    @staticmethod
    def read_dlvs(binary_data: bytes, read_point: int, 
                  nr_dlvs: int, nr_static: int, unit_row: list, 
                  data_row: list, dlvs: list) -> list:
        for idx, dlv in np.frombuffer(binary_data, [('DLVn', np.dtype('uint8')),
                                                   ('PDV', np.dtype('int32'))],
                                     count=nr_dlvs, offset=read_point):
            read_point += 5
            dvp = dlvs[idx] if idx < len(dlvs) else False
            if dvp:
                value = (int(dlv) + dvp['offset']) * dvp['scale']
                dlv = round(value * dvp['factor'] + dvp['add'], dvp['decimals'])
            if unit_row[idx + 1] is None:
                if dvp:
                    if 'unit' in dvp.keys():
                        unit_row[idx + 1] = dvp['unit']
            try:
                data_row[idx + nr_static] = dlv
            except IndexError:
                pass
        return [read_point, data_row, unit_row]

    def convert_yield_field(self):
        """Converts the yield output from lb/ac to kg/ha"""
        column = 'dry yield (lb/ac)'
        for j, task in enumerate(self.tasks):
            if isinstance(task, pd.DataFrame):
                self.tasks[j][column] = task[column] * 1.12085
                self.tasks[j].rename({'dry yield (lb/ac)': 'dry yield (kg/ha)'}, axis='columns', inplace=True)
