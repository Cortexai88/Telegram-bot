"""Safe JSON files: likhte waqt app band ho jaye / do thread ek saath likhein to file kharab na ho.
Kharab file mile to app crash nahi karti: .bad copy bana kar default se chalti hai."""
import json
import logging
import os
import shutil
import threading
import time

log = logging.getLogger("storage")
_LOCK = threading.Lock()


def load_json(path, default):
    """File na ho -> default. Kharab ho -> .bad copy + aakhri achi (.bak) copy, warna default."""
    if not os.path.exists(path):
        return default
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        bad = f"{path}.bad-{time.strftime('%Y%m%d-%H%M%S')}"
        try:
            shutil.copy(path, bad)
        except OSError:
            pass
        log.error("%s was damaged (%s). Saved a copy as %s.", path, e, bad)
        try:
            with open(path + ".bak", encoding="utf-8") as f:
                data = json.load(f)
            log.warning("%s restored from the last good backup.", path)
            return data
        except (OSError, ValueError):
            return default


def save_json(path, data, indent=None):
    """Pehle temp file, phir os.replace (atomic). Purani achi copy .bak mein."""
    text = json.dumps(data, indent=indent, default=str, ensure_ascii=False)
    with _LOCK:
        tmp = f"{path}.tmp{threading.get_ident()}"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            if os.path.exists(path):
                try:
                    shutil.copy(path, path + ".bak")
                except OSError:
                    pass
            os.replace(tmp, path)
        except OSError as e:
            log.error("Could not save %s: %s", path, e)
            try:
                os.remove(tmp)
            except OSError:
                pass
