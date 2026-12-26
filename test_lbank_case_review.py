import sqlite3
import tempfile
import unittest
from contextlib import closing
import lbank_case_review as c


class CaseReview(unittest.TestCase):
    def ctx(self,n):
        rows=[[60*i,100,105,95,100,1] for i in range(n)]
        return c.context(rows,dict(quote=100,frames={"1m":{"last_close_epoch":60*n}}))

    def test_levels(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=tmp+"/r"
            c.record(db,self.ctx(45),"sent",1,96,104)
            c.record(db,self.ctx(61),"no_setup",0)
            with closing(sqlite3.connect(db)) as con:
                self.assertEqual(con.execute("SELECT first_hit,status FROM reviews WHERE t=2700").fetchone(),("ambiguous","done"))

    def test_gap(self):
        ctx=self.ctx(50)
        self.assertIsNone(c.context(ctx["rows"][:-1],dict(frames={"1m":{"last_close_epoch":3000}})))

    def test_triangle(self):
        rows=[[60*i,100,110-i*.1 if i%6==3 else 101,95 if i%6==0 else 99,100,1] for i in range(45)]
        self.assertIn("하락삼각형",c.shape(rows)[0])

    def test_missing(self):
        self.assertIn("자료 부족",c.indicators({},1))
