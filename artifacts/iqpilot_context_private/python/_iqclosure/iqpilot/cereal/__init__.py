import os
import capnp

from iqpilot.cereal.schema_bin import load_schemas, package_dir

capnp.remove_import_hook()


CEREAL_PATH = os.path.dirname(os.path.abspath(__file__))
_iqdbc_dir = package_dir("iqdbc")
if os.path.isfile(os.path.join(CEREAL_PATH, "log.capnp")) and _iqdbc_dir is not None:
  iqdbc_import_path = os.path.join(os.path.realpath(_iqdbc_dir), "car")
  car, log, custom = load_schemas(CEREAL_PATH, iqdbc_import_path)
else:
  from importlib.resources import as_file, files

  with as_file(files("iqpilot.cereal")) as fspath, as_file(files("iqdbc")) as iqdbc_path:
    CEREAL_PATH = fspath.as_posix()
    iqdbc_import_path = os.path.join(os.path.realpath(iqdbc_path.as_posix()), "car")
    car, log, custom = load_schemas(CEREAL_PATH, iqdbc_import_path)
