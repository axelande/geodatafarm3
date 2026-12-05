"""Writing an ISO 11783-10 (ISOXML) prescription: TASKDATA.XML plus one
binary grid (Grid Type 2) with a single process-data variable. Shared by
the plugin's Create guide file (support_scripts/create_guiding_file.py)
and the web site's prescription files.

The binary grid stores one little-endian signed int32 per cell, in row
order from the south-west corner: rows south->north, and within a row
west->east, matching the GridMinimum origin declared in the XML.
"""
import io
import os
import struct
import zipfile

GRID_NAME = 'GRD00000'


def xml_attr(value) -> str:
    """Escape a string for safe use inside an XML attribute."""
    return (str(value).replace('&', '&amp;').replace('<', '&lt;')
            .replace('>', '&gt;').replace('"', '&quot;'))


def grid_bytes(grid, ncols: int, nrows: int) -> bytes:
    """``grid[row][col]`` (row 0 = southernmost) as int32 little-endian."""
    return b''.join(struct.pack('<i', int(grid[gj][gi]))
                    for gj in range(nrows) for gi in range(ncols))


def taskdata_xml(minx: float, miny: float, dlon: float, dlat: float,
                 ncols: int, nrows: int, ddi: str, task_name: str,
                 file_length: int, product: "dict | None" = None) -> str:
    """TASKDATA.XML for one task with a Grid Type 2 grid.

    If ``product`` (a dict with ``id`` and optionally ``name``) is given,
    its PDT definition is embedded and the PDV references it through
    ProductIdRef, so the prescription is tied to that product.
    """
    pdt_line = ''
    pdv_product_ref = ''
    if product and product.get('id'):
        pid = xml_attr(product['id'])
        pname = xml_attr(product.get('name', '') or product['id'])
        # A product definition must precede the task that refers to it.
        pdt_line = f'  <PDT A="{pid}" B="{pname}"/>\n'
        pdv_product_ref = f' C="{pid}"'
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<ISO11783_TaskData VersionMajor="4" VersionMinor="0"'
        ' ManagementSoftwareManufacturer="GeoDataFarm"'
        ' ManagementSoftwareVersion="1.0" DataTransferOrigin="1">\n'
        + pdt_line +
        f'  <TSK A="TSK1" B="{xml_attr(task_name)}" G="1">\n'
        '    <TZN A="1">\n'
        f'      <PDV A="{xml_attr(ddi)}" B="0"{pdv_product_ref}/>\n'
        '    </TZN>\n'
        f'    <GRD A="{miny:.9f}" B="{minx:.9f}" C="{dlat:.9f}"'
        f' D="{dlon:.9f}" E="{ncols}" F="{nrows}" G="{GRID_NAME}"'
        f' H="{file_length}" I="2" J="1"/>\n'
        '  </TSK>\n'
        '</ISO11783_TaskData>\n')


def taskdata_files(grid, minx, miny, dlon, dlat, ncols, nrows, ddi, task_name,
                   product=None) -> dict:
    """``{'TASKDATA.XML': bytes, 'GRD00000.BIN': bytes}``."""
    binary = grid_bytes(grid, ncols, nrows)
    xml = taskdata_xml(minx, miny, dlon, dlat, ncols, nrows, ddi, task_name,
                       len(binary), product)
    return {'TASKDATA.XML': xml.encode('utf-8'), GRID_NAME + '.BIN': binary}


def write_taskdata(out_folder: str, *args, **kwargs) -> str:
    """Writes ``<out_folder>/TASKDATA/`` (see :func:`taskdata_files` for the
    arguments) and returns that folder."""
    task_dir = os.path.join(out_folder, 'TASKDATA')
    os.makedirs(task_dir, exist_ok=True)
    for name, data in taskdata_files(*args, **kwargs).items():
        with open(os.path.join(task_dir, name), 'wb') as f:
            f.write(data)
    return task_dir


def taskdata_zip(*args, **kwargs) -> bytes:
    """A zip with ``TASKDATA/...`` (see :func:`taskdata_files`)."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, data in taskdata_files(*args, **kwargs).items():
            z.writestr('TASKDATA/' + name, data)
    return out.getvalue()
