"""Change seeded data the way a flow would (a new note), so prove can show reset_check notices it."""
import os
import sqlite3

con = sqlite3.connect(os.path.join('data', 'app.db'))
con.execute("insert into notes (owner, body) values ('member', 'changed by dirty.py')")
con.commit()
