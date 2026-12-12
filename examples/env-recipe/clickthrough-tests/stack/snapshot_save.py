"""Copy the SQLite database into $CT_SNAPSHOT_DIR with SQLite's backup API (consistent while the app runs)."""
import os
import sqlite3

source = sqlite3.connect(os.path.join('data', 'app.db'))
target = sqlite3.connect(os.path.join(os.environ['CT_SNAPSHOT_DIR'], 'app.db'))
source.backup(target)
target.close()
source.close()
