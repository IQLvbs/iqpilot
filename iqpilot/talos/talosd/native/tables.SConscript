Import('env')

import os
import subprocess
import sys

from SCons.Errors import UserError

gen_names = ('alert_tables_gen.h', 'alert_tables_gen.cc', 'sd_constants_gen.h')
gen_outputs = [File(f'gen/{n}') for n in gen_names]
generator = File('#iqpilot/talos/talosd/gen_tables.py')
listed = []
if not GetOption('clean'):
  try:
    listed = subprocess.check_output([sys.executable, '-B', generator.srcnode().abspath, '--inputs'],
                                     env={**os.environ, 'PYTHONPATH': Dir('#').abspath}, text=True).splitlines()
  except subprocess.CalledProcessError as error:
    raise UserError(f"alert tables (talosd/native/tables.SConscript): gen_tables.py --inputs failed with exit {error.returncode}, "
                    "see its error above") from None
gen_sources = [generator] + [File(path) for path in listed if path != generator.srcnode().abspath]
env.Command(gen_outputs, gen_sources,
            env.PrettyAction(f"PYTHONPATH={Dir('#').abspath} {sys.executable} $SOURCE {Dir('gen').abspath}", 'GEN'))

Return('gen_outputs')
