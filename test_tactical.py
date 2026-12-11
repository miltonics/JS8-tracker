"""Unit and integration tests for JS8-tracker tactical features."""

import os
import tempfile
import unittest

from tactical_parser import extract_tactical
import core
import parsing
from routes import stations
from routes import tactical


class TestTacticalParser(unittest.TestCase):
    def test_checkin_parsing(self):
        tac = extract_tactical(
            "K4ABC: @GHOSTNET CHECK-IN LOC:EM84 STAT:QRV TFC:NONE",
            source_station="K4ABC",
            group_name="@GHOSTNET",
        )
        self.assertEqual(tac.report_type, "CHECK-IN")
        self.assertEqual(tac.tactical_type, "CHECK-IN")
        self.assertEqual(tac.priority, "normal")
        self.assertEqual(tac.report_fields.get("LOC"), "EM84")
        self.assertEqual(tac.report_fields.get("STAT"), "QRV")
        self.assertEqual(tac.report_fields.get("TFC"), "NONE")

    def test_sitrep_and_salute_and_posrep_and_spot_and_wx(self):
        sitrep = extract_tactical(
            "N0CALL: @ALLCALL SITREP LOC:FN31 PWR:GEN WATER:OK COMMS:HF",
            source_station="N0CALL",
            group_name="@ALLCALL",
        )
        self.assertEqual(sitrep.report_type, "SITREP")
        self.assertEqual(sitrep.report_fields.get("PWR"), "GEN")
        self.assertEqual(sitrep.report_fields.get("WATER"), "OK")

        salute = extract_tactical(
            "KD9XYZ: W1AW SALUTE SIZE:2 VEH ACT:MOVING N LOC:EN52 TIME:1430Z EQUIP:RADIO",
            source_station="KD9XYZ",
            target_station="W1AW",
        )
        self.assertEqual(salute.report_type, "SALUTE")
        self.assertEqual(salute.report_fields.get("SIZE"), "2 VEH")
        self.assertEqual(salute.report_fields.get("LOC"), "EN52")

        posrep = extract_tactical(
            "W4CAT: @NET POSREP 38.89N 77.03W EM78 ALT:120M",
            source_station="W4CAT",
            group_name="@NET",
        )
        self.assertEqual(posrep.report_type, "POSREP")
        self.assertEqual(posrep.report_fields.get("GRID"), "EM78")
        self.assertEqual(posrep.report_fields.get("LATLON"), "38.89N 77.03W")

        spot = extract_tactical(
            "K7DEF: @GHOSTNET SPOTREP SUBJ:ROADBLOCK LOC:DN06 TIME:1815Z",
            source_station="K7DEF",
            group_name="@GHOSTNET",
        )
        self.assertEqual(spot.report_type, "SPOT")
        self.assertEqual(spot.report_fields.get("SUBJ"), "ROADBLOCK")

        wx = extract_tactical(
            "VA3GHI: @WX WX TEMP:14C WIND:15KMH NW BARO:1012MB SKY:OVERCAST",
            source_station="VA3GHI",
            group_name="@WX",
        )
        self.assertEqual(wx.report_type, "WX")
        self.assertEqual(wx.report_fields.get("TEMP"), "14C")
        self.assertEqual(wx.report_fields.get("SKY"), "OVERCAST")

    def test_store_and_forward_and_bulletins(self):
        msg_to = extract_tactical(
            "KM4JRD: KE8SWO MSG TO:W4CAT MEET AT 1900Z ON 40M",
            source_station="KM4JRD",
            target_station="KE8SWO",
        )
        self.assertEqual(msg_to.sf_kind, "msg_to")
        self.assertEqual(msg_to.sf_to_call, "W4CAT")
        self.assertEqual(msg_to.sf_body, "MEET AT 1900Z ON 40M")

        qry = extract_tactical(
            "W4CAT: KE8SWO QUERY MSGS?",
            source_station="W4CAT",
            target_station="KE8SWO",
        )
        self.assertEqual(qry.sf_kind, "query_msgs")

        qry_id = extract_tactical(
            "W4CAT: KE8SWO QUERY MSG 3",
            source_station="W4CAT",
            target_station="KE8SWO",
        )
        self.assertEqual(qry_id.sf_kind, "query_msg_id")
        self.assertEqual(qry_id.sf_msg_ref, "3")

        bul = extract_tactical(
            "K4FMM: @GHOSTNET BULLETIN NET STARTS 0100Z 7078",
            source_station="K4FMM",
            group_name="@GHOSTNET",
        )
        self.assertEqual(bul.sf_kind, "bulletin")

    def test_emergency_and_negative_cases(self):
        em = extract_tactical(
            "N1EMG: @ALLCALL EMERGENCY NEED:MEDICAL GRID EM73",
            source_station="N1EMG",
            group_name="@ALLCALL",
        )
        self.assertEqual(em.priority, "emergency")
        self.assertEqual(em.tactical_type, "EMERGENCY")

        hb = extract_tactical(
            "K4FMM: @HB HEARTBEAT EM96",
            source_station="K4FMM",
            group_name="@HB",
        )
        self.assertEqual(hb.priority, "normal")
        self.assertIsNone(hb.report_type)
        self.assertIsNone(hb.sf_kind)
        self.assertIsNone(hb.tactical_type)

        hear = extract_tactical(
            "W4CAT: KE8SWO HEARING KU4B W0MQD",
            source_station="W4CAT",
            target_station="KE8SWO",
        )
        self.assertIsNone(hear.report_type)
        self.assertIsNone(hear.sf_kind)


try:
    import db
    import js8_tracker_backend as backend
    HAS_BACKEND = True
except ImportError:
    HAS_BACKEND = False


@unittest.skipUnless(HAS_BACKEND, "backend dependencies not installed in active interpreter")
class TestTacticalBackendPipeline(unittest.TestCase):
    def setUp(self):
        self._orig_db = db.DB_PATH
        fd, self._tmp_db = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        db.DB_PATH = self._tmp_db
        backend.init_db()

    def tearDown(self):
        db.DB_PATH = self._orig_db
        if os.path.exists(self._tmp_db):
            os.remove(self._tmp_db)

    def test_builtin_selfcheck_and_tactical_routes(self):
        # Verify new tactical routes are registered on FastAPI app
        route_paths = set(backend.app.openapi()["paths"])   # routers are included lazily
        for expected in (
            "/api/tactical/digest",
            "/api/tactical/inbox",
            "/api/tactical/reports",
            "/api/tactical/nets",
            "/api/tactical/nets/{name}",
        ):
            self.assertIn(expected, route_paths)

        samples = [
            "K4ABC: @GHOSTNET CHECK-IN LOC:EM84 STAT:QRV TFC:NONE",
            "N0CALL: @GHOSTNET SITREP LOC:FN31 PWR:GEN WATER:OK COMMS:HF",
            "KM4JRD: KE8SWO MSG TO:W4CAT MEET AT 1900Z ON 40M",
            "K4FMM: @GHOSTNET BULLETIN NET STARTS 0100Z",
            "W4CAT: K4ABC HEARING",
            "N1EMG: @ALLCALL EMERGENCY NEED:MEDICAL GRID EM73",
        ]
        for line in samples:
            ev = parsing.classify_line(line)
            self.assertIsNotNone(ev)
            ev.band = "40m"
            core.store_event(ev)

        # Events endpoint exposes tactical_type and priority
        events = stations.api_events(limit=20, confidence=None, minutes=60, types=None, band="40m")
        self.assertTrue(any(e.tactical_type == "CHECK-IN" for e in events))
        self.assertTrue(any(e.priority == "emergency" for e in events))

        # Digest check
        dig = tactical.api_tactical_digest(minutes=60, band="40m")
        self.assertEqual(dig["summary"]["emergency_count"], 1)
        self.assertEqual(dig["summary"]["report_count"], 2)
        self.assertEqual(dig["summary"]["bulletin_count"], 1)
        self.assertGreaterEqual(dig["summary"]["msg_count"], 1)
        self.assertEqual(len(dig["mailbox_summary"]), 1)
        self.assertEqual(dig["mailbox_summary"][0]["to_call"], "W4CAT")
        self.assertEqual(dig["mailbox_summary"][0]["pending_count"], 1)

        # Query MSGS updates pending status to queried
        q_ev = parsing.classify_line("W4CAT: KE8SWO QUERY MSGS?")
        q_ev.band = "40m"
        core.store_event(q_ev)

        inb = tactical.api_tactical_inbox(minutes=60, band=None, kind="mail", call=None, limit=50)
        self.assertEqual(inb["mailbox_summary"][0]["pending_count"], 0)
        self.assertEqual(inb["items"][0]["status"], "queried")
        self.assertEqual(inb["items"][0]["relay_call"], "KE8SWO")

        # Reports endpoint
        reps = tactical.api_tactical_reports(minutes=60, band=None, report_type="SITREP", limit=50)
        self.assertEqual(len(reps["items"]), 1)
        self.assertEqual(reps["items"][0]["fields"]["PWR"], "GEN")

        # Net switcher + pin + NCS config
        pin_res = tactical.api_tactical_net_update(
            "ghostnet",
            tactical.NetConfigUpdate(pinned=True, net_control="K4ABC", notes="Primary 40m net"),
        )
        self.assertEqual(pin_res["name"], "@GHOSTNET")
        self.assertTrue(pin_res["pinned"])

        nets = tactical.api_tactical_nets(minutes=60, band=None)
        ghost = next(n for n in nets if n["name"] == "@GHOSTNET")
        self.assertTrue(ghost["pinned"])
        self.assertEqual(ghost["net_control"], "K4ABC")
        self.assertEqual(ghost["checkin_count"], 1)
        k4abc = next(m for m in ghost["roster"] if m["callsign"] == "K4ABC")
        self.assertTrue(k4abc["is_ncs"])
        self.assertTrue(k4abc["checked_in"])
        self.assertTrue(any(h["call"] == "W4CAT" for h in k4abc["heard_by"]))

        # Pruning runs cleanly
        deleted = db.prune_db()
        self.assertEqual(deleted, 0)


if __name__ == "__main__":
    unittest.main()
