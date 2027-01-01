import sys

from pathlib import Path

# sourcefiles/ is the package root for the entire application (jetsoftime.*,
# editorui.*, practice.*, eventast.*, etc.). The repo root is also appended
# solely so test_pc_scene_compare.py can import the standalone root
# ct_scene_script.py module when pytest is invoked from inside sourcefiles/.
_SOURCEFILES_DIR = Path(__file__).resolve().parent.parent
_REPO_ROOT_DIR = _SOURCEFILES_DIR.parent
for _path_entry in (str(_SOURCEFILES_DIR), str(_REPO_ROOT_DIR)):
    if _path_entry not in sys.path:
        sys.path.append(_path_entry)
