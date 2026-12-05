import os


def getfile_insensitive(path: str) -> str:
    """``path`` with its file name matched case-insensitively (TASKDATA.XML,
    TaskData.xml ... all occur), or "Not found"."""
    directory, filename = os.path.split(path)
    directory, filename = (directory or '.'), filename.lower()
    for f in os.listdir(directory):
        newpath = os.path.join(directory, f)
        if os.path.isfile(newpath) and f.lower() == filename:
            return newpath
    return "Not found"
