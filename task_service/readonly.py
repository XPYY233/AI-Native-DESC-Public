"""Explicit read-only public facade; no schema initialization or dispatch."""
from pathlib import Path
from urllib.parse import quote
import sqlite3
from .service import Service,Fault

class ReadOnlyService(Service):
    def __init__(self,database,policy):
        self.database=Path(database).absolute();self.policy=Path(policy).absolute()
        self._policy()
    def inspect_physics(self,task_id):
        self._policy()
        if not self.database.is_file():raise Fault('NOT_FOUND_OR_FORBIDDEN')
        db=sqlite3.connect('file:'+quote(str(self.database),safe='/')+'?mode=ro',uri=True)
        db.row_factory=sqlite3.Row
        try:
            db.execute('PRAGMA query_only=ON')
            return self._object(db,task_id,'physics')
        finally:db.close()
    def _db(self):
        raise Fault('READ_ONLY_FACADE')
