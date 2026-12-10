"""Child process adapter; never discovers a directory or calls test script mains."""
import importlib.util
import json
import sys
import unittest
from pathlib import Path
if __name__=='__main__':
    path=Path(sys.argv[1]).resolve();sys.path.insert(0,str(path.parent))
    spec=importlib.util.spec_from_file_location('quality_selected_test',path)
    module=importlib.util.module_from_spec(spec)
    try:spec.loader.exec_module(module)
    except (ImportError,AttributeError,OSError) as error:
        Path(sys.argv[2]).write_text(json.dumps(dict(environmentError=str(error))),encoding='utf-8')
        sys.exit(2)
    result=unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromModule(module))
    Path(sys.argv[2]).write_text(json.dumps(dict(testsRun=result.testsRun,skipped=[(str(t),r) for t,r in result.skipped],
        failures=[(str(t),r) for t,r in result.failures],errors=[(str(t),r) for t,r in result.errors])),encoding='utf-8')
    sys.exit(0 if result.wasSuccessful() else 1)
