import sys, shutil
from pathlib import Path
W = Path('<scratch>/v22ui')
sys.path.insert(0, str(W/'tests')); sys.path.insert(0, str(W/'scripts'))
import test_ct_graph_diagnose as d
import ct_graph
root = Path(sys.argv[1])
if root.exists(): shutil.rmtree(root)
root.mkdir(parents=True)
d.run_checkout(root)
ct_graph.build(root)
print(root)
