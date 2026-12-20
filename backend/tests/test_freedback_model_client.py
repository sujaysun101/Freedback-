"""Tests use a LOCAL TEST STUB. The stub is not Sujay's model."""
import json, sys, threading, time, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from services.freedback_model_client import *

GOOD={"summary":"Logo feels small","intent":"Increase prominence","confidence":0.8,
 "tasks":[{"title":"Enlarge logo","description":"Increase hero logo size","type":"design","priority":"medium",
 "acceptance_criteria":["Logo is visibly larger"],"clarifying_questions":[]}],
 "missing_information":[],"suggested_client_reply":"We will make the logo more prominent."}
MODE={"kind":"good"}
class Stub(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def sendj(self,obj):
        b=json.dumps(obj).encode(); self.send_response(200); self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self): self.sendj({"status":"ok","checkpoint":"TEST STUB, not a model","weights_loaded":False})
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length",0)))
        if MODE["kind"]=="slow": time.sleep(0.6)
        self.sendj(GOOD if MODE["kind"] in ("good","slow") else {"summary":"bad"})
class T(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv=ThreadingHTTPServer(("127.0.0.1",0),Stub); cls.url=f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever,daemon=True).start()
    @classmethod
    def tearDownClass(cls): cls.srv.shutdown()
    def setUp(self): MODE["kind"]="good"
    def test_success(self):
        r=FreedbackModelClient(self.url).translate("make the logo bigger"); self.assertEqual(r.tasks[0].title,"Enlarge logo"); self.assertEqual(r.confidence,0.8)
    def test_invalid_input(self):
        with self.assertRaises(ModelInputError): FreedbackModelClient(self.url).translate("  ")
    def test_malformed_output(self):
        MODE["kind"]="bad"
        with self.assertRaises(ModelBadOutput): FreedbackModelClient(self.url).translate("pop")
    def test_timeout(self):
        MODE["kind"]="slow"
        with self.assertRaises(ModelTimeout): FreedbackModelClient(self.url,timeout=0.1).translate("pop")
    def test_health_truthful(self):
        h=FreedbackModelClient(self.url).health(); self.assertFalse(h["weights_loaded"]); self.assertIn("TEST STUB",h["checkpoint"])
    def test_model_down(self):
        c=FreedbackModelClient("http://127.0.0.1:9",timeout=0.2)
        self.assertEqual(c.health()["status"],"unavailable")
        with self.assertRaises(ModelUnavailable): c.translate("pop")
if __name__=="__main__": unittest.main()
