import unittest
from unittest.mock import Mock
from src.collector import collect,parse_xml
class Tests(unittest.TestCase):
    def test_xml(self):
        self.assertEqual(parse_xml(b'<highscore timestamp="1"><player id="5" score="10" position="2"/></highscore>'),('1',{5:[10,2]}))
    def test_seven_requests(self):
        session=Mock()
        session.get.return_value.content=b'<highscore><player id="5" score="10" position="2"/></highscore>'
        rows,times=collect(session,'https://s279-en.ogame.gameforge.com')
        self.assertEqual(session.get.call_count,7)
        self.assertEqual(len(rows[5]),7)
    def test_host(self):
        with self.assertRaises(ValueError):collect(Mock(),'https://example.com')
