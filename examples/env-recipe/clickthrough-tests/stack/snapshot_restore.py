"""Load the SQLite database from $CT_SNAPSHOT_DIR into data/app.db with SQLite's backup API."""
import os
import sqlite3

source = sqlite3.connect(os.path.join(os.environ['CT_SNAPSHOT_DIR'], 'app.db'))
target = sqlite3.connect(os.path.join('data', 'app.db'))
source.backup(target)
target.close()
source.close()
