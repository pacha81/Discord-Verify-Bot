from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json
import stability
from storage import Requests


class StabilityTests(TestCase):
    def test_retention_and_gaps(self):
        root=Path(self.enterContext(TemporaryDirectory()))
        db=Requests(root/'data/verify.sqlite3',b'x'*32)
        self.enterContext(db.instance())
        self.enterContext(patch('admin_tools.ROOT',root))
        self.enterContext(patch('vault.master',return_value=db.key))
        data=dict(ram=60,online=True,born=3,performance={'db':{'p95':.3}},token='private')
        with patch('stability.time.time',return_value=1000020) as clock:
            stability.collect(db,data,5,0,0)
            clock.return_value+=stability.WINDOW
            stability.collect(db,data,6,0,0)
            stability.collect(db,data,6,0,0)
            clock.return_value+=120
            data.update(online=False,ram=61)
            stability.collect(db,data,7,1,2)
            report=stability.report()
        self.assertEqual(len(report),5)
        self.assertEqual(report[0]['missing'],58)
        self.assertEqual(report[0]['online'],1)
        self.assertEqual(report[0]['errors'],2)
        self.assertEqual(report[-1]['tasks_max'],7)
        self.assertNotIn('private',json.dumps(report))
        with db.open() as con:
            self.assertEqual(con.execute('SELECT count(*) FROM stability').fetchone()[0],2)

    def test_seven_days_simulated(self):
        record=dict(disconnects=0,errors=0,born=1,online=True,ram=60,db_mib=2,backup=None,backup_error=False,sweep_late=False)
        report=stability.summarize([(n*60,record) for n in range(10080)],10079*60)
        self.assertEqual([r['samples'] for r in report],[60,360,1440,4320,10080])
        self.assertTrue(all(r['missing']==0 for r in report))
