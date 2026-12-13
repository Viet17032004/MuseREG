"""WebUI 后端、邮箱 OTP 解析、邀请码裂变与导出全链路冒烟测试（使用临时数据库，零污染真实 webui.db）。"""

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def test_mail_provider_otp_formats():
    from mail_providers.icloud_relay import parse_relay_html

    # 1) muse-protocol 标准 OTP JSON 源
    feed_json = json.dumps([
        {"otp": "111111", "time": "2026-11-16T10:00:00Z"},
        {"otp": "882910", "time": "2026-11-16T10:05:00Z"},
    ])
    msgs = parse_relay_html(feed_json)
    assert len(msgs) == 2 and msgs[0]["otp"] == "882910" and msgs[0]["strict_utc"] is True, msgs

    # 2) 本地 4173 iCloud 工作台：空收件箱不得误走 fallback
    empty_4173 = json.dumps({"email": "test@icloud.com", "message": None})
    assert parse_relay_html(empty_4173) == []

    # 3) 本地 4173：若最新一封是旧 OpenAI 邮件，应严格忽略，防止共用邮箱串码
    openai_4173 = json.dumps({
        "email": "test@icloud.com",
        "message": {
            "id": "m-old",
            "subject": "Your ChatGPT code is 999999",
            "sender": "noreply@tm.openai.com",
            "code": "999999",
            "bodyText": "Your OpenAI verification code is 999999",
            "receivedAt": "2026-11-16T11:00:00.000Z",
        },
    })
    assert parse_relay_html(openai_4173) == []

    # 4) 本地 4173：收到 Muse / Meta 验证码邮件，准确提取
    muse_4173 = json.dumps({
        "email": "test@icloud.com",
        "message": {
            "id": "m-muse-1",
            "subject": "Muse 確認コード",
            "sender": "noreply_at_muse_ai_abc@icloud.com",
            "code": "654321",
            "bodyText": "Muse の認証コードは 654321 です。",
            "receivedAt": "2026-11-16T12:00:00.000Z",
        },
    })
    msgs_muse = parse_relay_html(muse_4173)
    assert len(msgs_muse) == 1 and msgs_muse[0]["otp"] == "654321", msgs_muse
    print("[PASS] mail_provider_otp_formats")


def test_peemail_provider_mock():
    from mail_providers import create_mail_provider

    class MockResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.text = json.dumps(payload)

        def json(self):
            return self._payload

    class MockSession:
        def get(self, url, headers=None, params=None, timeout=15):
            if url.endswith("/api/config"):
                return MockResp(200, {"domain": "peemail.top"})
            if url.endswith("/api/messages"):
                to = (params or {}).get("to", "")
                if to.startswith("probe_"):
                    return MockResp(200, {"messages": []})
                now_ms = int(os.environ.get("_MOCK_NOW_MS", "2000000000000"))
                return MockResp(200, {
                    "messages": [
                        {
                            "id": "old-1",
                            "to_addr": to,
                            "from_addr": "noreply@muse.ai",
                            "subject": "Muse 確認コード",
                            "otp": "111111",
                            "created_at": now_ms - 60000,
                        },
                        {
                            "id": "new-2",
                            "to_addr": to,
                            "from_addr": "noreply@muse.ai",
                            "subject": "Muse 確認コード",
                            "text": "Muse の認証コードは 741852 です。",
                            "otp": "741852",
                            "created_at": now_ms + 2000,
                        },
                    ]
                })
            return MockResp(404, {})

    p = create_mail_provider("peemail", {"peemail_api_url": "https://peemail.top", "peemail_prefix": "muse_"})
    p._session = MockSession()
    assert p.self_test()["ok"] is True
    email = p.create_mailbox()
    assert email.startswith("muse_") and email.endswith("@peemail.top"), email
    os.environ["_MOCK_NOW_MS"] = "2000000000000"
    try:
        code = p.wait_for_otp(email, timeout=15, issued_after=2000000000.0)
        assert code == "741852", code
    finally:
        os.environ.pop("_MOCK_NOW_MS", None)
    print("[PASS] peemail_provider_mock")


def test_mail_tm_provider_mock():
    from mail_providers import create_mail_provider, list_providers

    assert any(p["kind"] == "mail_tm" for p in list_providers())

    class MockResp:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.text = json.dumps(payload)

        def json(self):
            return self._payload

    class MockSession:
        def get(self, url, headers=None, params=None, timeout=15):
            if url.endswith("/domains"):
                return MockResp(200, [{"id": "d1", "domain": "euploading.com", "isActive": True, "isPrivate": False}])
            if url.endswith("/messages"):
                assert headers and headers.get("authorization") == "Bearer jwt-tok-1"
                return MockResp(200, [
                    {"id": "old-m", "createdAt": "2020-01-01T00:00:00+00:00"},
                    {"id": "new-m", "createdAt": "2035-01-01T00:00:00+00:00"},
                ])
            if url.endswith("/messages/new-m"):
                return MockResp(200, {
                    "id": "new-m",
                    "subject": "Muse confirmation code",
                    "text": "Your Muse verification code is 849201.",
                })
            return MockResp(404, {})

        def request(self, method, url, headers=None, params=None, json=None, timeout=15):
            if url.endswith("/accounts"):
                return MockResp(201, {"id": "acc1", "address": json["address"]})
            if url.endswith("/token"):
                return MockResp(200, {"token": "jwt-tok-1"})
            return MockResp(404, {})

    p = create_mail_provider("mail_tm", {"mail_tm_prefix": "rm"})
    p._session = MockSession()
    st = p.self_test()
    assert st["ok"] is True and "euploading.com" in st["message"], st
    email = p.create_mailbox()
    assert email.startswith("rm") and email.endswith("@euploading.com"), email
    code = p.wait_for_otp(email, timeout=15, issued_after=1900000000.0)
    assert code == "849201", code
    print("[PASS] mail_tm_provider_mock")


def test_zioproxy_integration_mock():
    with tempfile.TemporaryDirectory() as tmp:
        from webui import db, zioproxy
        orig_db = db.DB_PATH
        try:
            db.DB_PATH = Path(tmp) / "test_zio.db"
            db.init_db()

            parsed = zioproxy.parse_open_target("https://api.zioproxy.com/api/v1/open/change-ip/ZP-TEST-1")
            assert parsed["key"] == "ZP-TEST-1"
            assert parsed["get_url"].endswith("/open/get-proxy/ZP-TEST-1")
            assert parsed["rotate_url"].endswith("/open/change-ip/ZP-TEST-1")

            calls = []

            def fake_http(method, url, **kwargs):
                calls.append((method, url))
                if "/open/get-proxy/" in url:
                    return 200, {
                        "status": "success",
                        "proxy": {
                            "key": "ZP-TEST-1",
                            "httpProxy": "1.2.3.4:8080:u1:p1",
                            "socks5Proxy": "1.2.3.4:1080:u1:p1",
                        },
                    }
                if "/open/change-ip/" in url:
                    return 200, {
                        "status": "success",
                        "proxy": {"ip": "5.6.7.8", "city": "Tokyo"},
                        "message": "OK",
                    }
                return 404, {}

            from fastapi.testclient import TestClient
            from webui.app import app

            with patch.object(zioproxy, "_http_call", side_effect=fake_http):
                client = TestClient(app)
                r_imp = client.post("/api/zioproxy/import_open", json={"keys_text": "ZP-TEST-1", "protocol": "http"})
                assert r_imp.status_code == 200, r_imp.text
                body = r_imp.json()
                assert body["proxies"] == ["1.2.3.4:8080:u1:p1"], body
                assert zioproxy.get_rotate_target("1.2.3.4:8080:u1:p1").endswith("/open/change-ip/ZP-TEST-1")

                r_rot = client.post("/api/zioproxy/rotate", json={"target_or_proxy": "1.2.3.4:8080:u1:p1"})
                assert r_rot.status_code == 200 and r_rot.json()["ip"] == "5.6.7.8", r_rot.json()
            print("[PASS] zioproxy_integration_mock")
        finally:
            db.close_connections()
            db.DB_PATH = orig_db


def test_db_and_fastapi_routes():
    with tempfile.TemporaryDirectory() as tmp:
        from webui import db
        orig_db = db.DB_PATH
        try:
            db.DB_PATH = Path(tmp) / "test_webui.db"
            db._invite_inflight.clear()
            db.init_db()

            from fastapi.testclient import TestClient
            from webui.app import app

            client = TestClient(app)

            # 1) 静态首页 + 健康检查
            r_root = client.get("/")
            assert r_root.status_code == 200 and "MuseReg" in r_root.text
            r_health = client.get("/api/health")
            assert r_health.status_code == 200 and r_health.json()["ok"] is True

            # 2) 导入邮箱（2段格式 & Outlook 4段 | / ---- 两种顺序）
            r_imp = client.post("/api/import", json={
                "kind": "icloud_relay",
                "text": "u1@icloud.com----http://127.0.0.1:4173/openapi/mail/u1%40icloud.com/tok1/latest\n"
                        "u2@icloud.com----https://otp.example/u2",
            })
            assert r_imp.status_code == 200 and r_imp.json()["inserted"] == 2

            r_out = client.post("/api/import", json={
                "kind": "outlook",
                "text": "o1@hotmail.com|pass1|M.C500_FAKE_REFRESH_TOKEN_1234567890|9e5f94bc-e8a4-4e73-b8be-63364c29d753\n"
                        "o2@outlook.com----pass2----9e5f94bc-e8a4-4e73-b8be-63364c29d753----M.C500_FAKE_REFRESH_TOKEN_0987654321",
            })
            assert r_out.status_code == 200 and r_out.json()["inserted"] == 2, r_out.text
            acc1 = db.get_account("o1@hotmail.com")
            acc2 = db.get_account("o2@outlook.com")
            assert acc1["client_id"] == "9e5f94bc-e8a4-4e73-b8be-63364c29d753"
            assert acc1["refresh_token"].startswith("M.C500_")
            assert acc2["client_id"] == "9e5f94bc-e8a4-4e73-b8be-63364c29d753"
            assert acc2["refresh_token"].startswith("M.C500_")

            # 3) 导入种子邀请码 + 并发领用与用满逻辑
            r_inv = client.post("/api/invites/import", json={"text": "SEED-CODE-01", "max_uses": 2})
            assert r_inv.status_code == 200 and r_inv.json()["inserted"] == 1
            assert r_inv.json()["stats"]["remaining_uses"] == 2

            c1 = db.claim_invite_code()
            c2 = db.claim_invite_code()
            c3 = db.claim_invite_code()
            assert c1 == "SEED-CODE-01" and c2 == "SEED-CODE-01" and c3 is None
            db.finish_invite_code("SEED-CODE-01", True, "redeemed")
            db.finish_invite_code("SEED-CODE-01", True, "redeemed")
            st = db.invite_stats()
            assert st["exhausted"] == 1 and st["remaining_uses"] == 0, st

            # 4) 注册结果入库与导出格式校验
            db.save_registered({
                "email": "u1@icloud.com",
                "account_id": "frl-998877",
                "access_token": "frl_tok_xxx",
                "session_token": "hatch_sess_cookie_value_886chars",
                "status": "redeemed",
                "stage": "own_code",
                "own_code": "NEW-MUSE-CODE",
                "used_invite_code": "SEED-CODE-01",
                "ip": "203.0.113.88",
                "first_name": "ハルト",
                "last_name": "佐藤",
                "date_of_birth": "1994-05-12",
            })

            r_reg = client.get("/api/registered?filter=has_own_code")
            assert r_reg.status_code == 200 and r_reg.json()["total"] == 1
            item = r_reg.json()["items"][0]
            assert item["own_code"] == "NEW-MUSE-CODE" and item["st_len"] > 10

            db.save_registered({
                "email": "u7@icloud.com",
                "account_id": "frl-777",
                "status": "registered_unactivated",
                "stage": "session_bootstrap",
            })
            r_10 = client.get("/api/registered?filter=live_10").json()
            r_7 = client.get("/api/registered?filter=unactivated_7").json()
            assert r_10["total"] == 1 and r_10["items"][0]["email"] == "u1@icloud.com", r_10
            assert r_7["total"] == 1 and r_7["items"][0]["email"] == "u7@icloud.com", r_7
            assert r_10["summary"]["live_10"] == 1 and r_10["summary"]["unactivated_7"] == 1, r_10["summary"]
            db.delete_registered("u7@icloud.com")

            r_exp = client.post("/api/registered/export", json={"format": "own_codes", "all": True})
            assert r_exp.status_code == 200 and r_exp.json()["text"] == "NEW-MUSE-CODE"

            r_exp_full = client.post("/api/registered/export", json={"format": "full_relay", "all": True})
            assert "u1@icloud.com----hatch_sess_cookie_value_886chars----NEW-MUSE-CODE----http://127.0.0.1:4173" in r_exp_full.json()["text"]

            # Kiểm tra format email|password|own_code|full_cookie (fallback hatch_sess & full cookie + password)
            r_exp_pipe = client.post("/api/registered/export", json={"format": "pipe_cookie", "all": True})
            assert r_exp_pipe.status_code == 200
            assert r_exp_pipe.json()["text"] == "u1@icloud.com||NEW-MUSE-CODE|hatch_sess=hatch_sess_cookie_value_886chars"

            db.save_registered({
                "email": "u2@merepost.com",
                "password": "uictBDuk7EVt!6!A",
                "session_token": "sess_u2_val",
                "cookie_header": "wd=1440x820; dpr=2; datr=abc; hatch_sess=sess_u2_val; ps_n=0",
                "status": "redeemed",
                "stage": "own_code",
                "own_code": "QVXENZ",
            })
            r_exp_pipe_u2 = client.post("/api/registered/export", json={
                "format": "pipe_cookie",
                "emails": ["u2@merepost.com"],
            })
            assert r_exp_pipe_u2.status_code == 200
            assert (
                r_exp_pipe_u2.json()["text"]
                == "u2@merepost.com|uictBDuk7EVt!6!A|QVXENZ|wd=1440x820; dpr=2; datr=abc; hatch_sess=sess_u2_val; ps_n=0"
            )
            db.delete_registered("u2@merepost.com")

            # Kiểm tra MuseClient.cookie_header_string() lọc đúng domain muse.ai và bảo toàn thứ tự
            from musepy.client import MuseClient
            mc = MuseClient(impersonate="chrome142", lang="en")
            try:
                mc.set_cookie_header("wd=1366x900; dpr=1.25; hatch_sess=tok123; ps_n=0")
                mc.s.cookies.set("other", "skip_me", domain="example.com", path="/")
                hdr_out = mc.cookie_header_string()
                assert "wd=1366x900" in hdr_out and "hatch_sess=tok123" in hdr_out and "ps_n=0" in hdr_out
                assert "skip_me" not in hdr_out
            finally:
                mc.close()

            r_exp_json = client.post("/api/registered/export", json={"format": "json_all", "all": True})
            assert r_exp_json.status_code == 200 and r_exp_json.json()["mode"] == "download"

            # Kiểm tra chọn tất cả theo bộ lọc (/api/registered/emails) & Thùng rác (soft-delete, restore, empty_trash)
            db.save_registered({
                "email": "trash_me@icloud.com",
                "account_id": "frl-trash-1",
                "session_token": "sess_trash_1",
                "status": "activated",
                "stage": "own_code",
            })
            r_emails_all = client.get("/api/registered/emails?filter=all").json()
            assert "u1@icloud.com" in r_emails_all["emails"] and "trash_me@icloud.com" in r_emails_all["emails"]
            assert "trash_me@icloud.com" in r_emails_all["tier10_emails"]

            r_trash = client.post("/api/registered/bulk_delete", json={"emails": ["trash_me@icloud.com"]})
            assert r_trash.status_code == 200 and r_trash.json()["deleted"] == 1 and r_trash.json()["trashed"] == 1
            r_active_after = client.get("/api/registered?filter=all").json()
            assert r_active_after["total"] == 1 and r_active_after["summary"]["trash"] == 1
            r_trash_list = client.get("/api/registered?filter=trash").json()
            assert r_trash_list["total"] == 1 and r_trash_list["items"][0]["email"] == "trash_me@icloud.com"
            assert "trash_me@icloud.com" not in client.post("/api/registered/export", json={"format": "own_codes", "all": True}).json()["emails"]

            r_restore = client.post("/api/registered/restore", json={"emails": ["trash_me@icloud.com"]})
            assert r_restore.status_code == 200 and r_restore.json()["restored"] == 1
            assert client.get("/api/registered?filter=all").json()["total"] == 2
            assert client.get("/api/registered?filter=trash").json()["total"] == 0

            assert client.delete("/api/registered/trash_me@icloud.com").status_code == 200
            assert client.get("/api/registered?filter=trash").json()["total"] == 1
            r_empty = client.post("/api/registered/empty_trash")
            assert r_empty.status_code == 200 and r_empty.json()["deleted"] == 1
            assert client.get("/api/registered?filter=trash").json()["total"] == 0

            # Kiểm tra /api/registered/check_live phân biệt live vs checkpoint vs forbidden + all=True
            db.save_registered({
                "email": "cp_user@icloud.com",
                "account_id": "frl-cp-1",
                "session_token": "sess_cp_1",
                "status": "redeemed",
                "stage": "own_code",
            })
            with patch("webui.app.check_account_live") as m_chk:
                m_chk.side_effect = lambda cred, **kw: (
                    {"status": "checkpoint", "label": "Bị xác minh (Checkpoint)", "checkpoint_url": "https://auth.meta.com/checkpoints/675270400317265/"}
                    if cred["email"] == "cp_user@icloud.com"
                    else {"status": "live", "label": "TK sống (200)", "own_code": "OWN-1"}
                )
                r_chk = client.post("/api/registered/check_live", json={"all": True, "filter": "all", "concurrency": 2})
                assert r_chk.status_code == 200
                chk_data = r_chk.json()
                assert chk_data["total_checked"] == 2
                assert chk_data["summary"]["live"] == 1 and chk_data["summary"]["checkpoint"] == 1
                assert client.get("/api/registered?filter=checkpoint").json()["total"] == 1
                assert client.get("/api/registered?filter=all").json()["summary"]["checked_checkpoint"] == 1
            client.post("/api/registered/bulk_delete", json={"emails": ["cp_user@icloud.com"], "permanent": True})

            # Kiểm tra hệ thống version & bảo vệ DB khi đồng bộ update
            from webui import updater
            r_ver = client.get("/api/system/version")
            assert r_ver.status_code == 200 and r_ver.json()["version"]
            r_ucfg = client.post("/api/system/update/config", json={"repo": "demo-user/RegMuse", "branch": "main", "auto_update": True})
            assert r_ucfg.status_code == 200 and r_ucfg.json()["repo"] == "https://github.com/demo-user/RegMuse" and r_ucfg.json()["auto_update"] is True
            with tempfile.TemporaryDirectory() as u_tmp:
                src = Path(u_tmp) / "src"
                dst = Path(u_tmp) / "dst"
                src.mkdir()
                dst.mkdir()
                (src / "VERSION").write_text("9.9.9", encoding="utf-8")
                (src / "webui").mkdir()
                (src / "webui" / "webui.db").write_text("OVERWRITE_BAD", encoding="utf-8")
                (dst / "webui").mkdir()
                (dst / "webui" / "webui.db").write_text("KEEP_MY_DATA", encoding="utf-8")
                copied = updater._sync_extracted_tree(src, dst)
                assert copied == 1
                assert (dst / "VERSION").read_text(encoding="utf-8") == "9.9.9"
                assert (dst / "webui" / "webui.db").read_text(encoding="utf-8") == "KEEP_MY_DATA"

            # Đảm bảo không báo "update_available" khi bản cục bộ có VERSION cao hơn remote
            class _MockResp:
                def __init__(self, status_code, json_data=None, text=""):
                    self.status_code = status_code
                    self._json = json_data
                    self.text = text
                def json(self):
                    return self._json
            class _MockHttp:
                def __init__(self, *a, **kw): pass
                def __enter__(self): return self
                def __exit__(self, *a): pass
                def get(self, url, **kw):
                    if "/commits/" in url:
                        return _MockResp(200, {"sha": "oldsha123456", "commit": {"message": "old"}})
                    return _MockResp(200, text="2.0.0\n")
            with patch("webui.updater.httpx.Client", _MockHttp):
                chk_down = updater.check_for_updates()
                assert chk_down["ok"] is True and chk_down["update_available"] is False, chk_down

            print("[PASS] db_and_fastapi_routes")
        finally:
            db.close_connections()
            db.DB_PATH = orig_db
            db._invite_inflight.clear()


def test_muse_flow_end_to_end_mock():
    from auth_flow import MuseFlow, MuseFlowError

    class DummyMail:
        display_name = "Dummy"
        def create_mailbox(self):
            return "test_muse@icloud.com"
        def wait_for_otp(self, email_addr, timeout=45, issued_after=None):
            return "612890"

    class MockMuseClient:
        def __init__(self, proxy=None, impersonate="chrome142", lang="ja", timeout=30):
            self.fp = impersonate
            self.lang = lang
            self.s = None
            self.tos_content_version = None
            self._waitlist = False

        def open_home(self): pass
        def restart(self, resume=False): return "csrf_mock_123"
        def send_otp(self, email): return {}
        def confirm_otp(self, code):
            assert code == "612890"
            self.tos_content_version = "ntm_dynamic_v4"
            return {"registration_state": "completion_required", "tos": {"content_version": "ntm_dynamic_v4"}}
        def register_completion(self, dob, first, last, remember_device=True):
            return {"auth_meta_session": {"frl_access_token": "frl_at_mock", "frl_account_id": "uid_mock_88"}}
        def session_cookie(self, name="hatch_sess"):
            return "hatch_sess_mock_value"
        def cookie_header_string(self):
            return "wd=1440x820; dpr=2; datr=mock_datr; hatch_sess=hatch_sess_mock_value; ps_n=0"
        def activate_session(self, token):
            return {
                "state": "disclosure",
                "disclosure_text": "動的同意文",
                "disclosure_version": "HATCH_ROW_v0",
                "resolved_destination": "main_app",
                "source_url": "https://muse.ai/",
            }
        def accept_tos(self, onboarding=None): pass
        def wake_vm(self): return "11111111-2222-3333-4444-555555555555"
        def stateful_sharing(self): pass
        def is_live(self): return True
        def redeem(self, code): return True, "redeemed"
        def scratch_code(self): return "HARVESTED-CODE-99"
        def close(self): pass

    harvested = []
    early_saved = []
    with patch("auth_flow.MuseClient", MockMuseClient), patch("auth_flow.resolve_exit_ip", return_value="133.242.10.20"):
        flow = MuseFlow(
            proxy="jp.example:8000:u:p",
            redeem_mode="pool",
            on_early_save=lambda r: early_saved.append(r.account_id),
            claim_pool_code=lambda: "POOL-SEED-1",
            finish_pool_code=lambda c, ok, r: None,
            on_own_code=lambda own, em: harvested.append((own, em)),
        )
        res = flow.run_register(DummyMail())
        assert res.status == "redeemed"
        assert res.account_id == "uid_mock_88"
        assert res.own_code == "HARVESTED-CODE-99"
        assert "wd=1440x820" in res.cookie_header and "hatch_sess=hatch_sess_mock_value" in res.cookie_header
        assert res.ip == "133.242.10.20"
        assert early_saved == ["uid_mock_88"]
        assert harvested == [("HARVESTED-CODE-99", "test_muse@icloud.com")]
    assert MuseFlow(impersonate="auto").impersonate != "auto"
    print("[PASS] muse_flow_end_to_end_mock")


def test_cross_invite_mock():
    import time as _time
    from webui import cross_invite, db

    with tempfile.TemporaryDirectory() as tmp:
        orig_db = db.DB_PATH
        db.close_connections()
        db.DB_PATH = Path(tmp) / "test_cross.db"
        db.init_db()
        try:
            # 1) Parse external account lines + target codes
            ext = cross_invite.parse_session_accounts(
                "ext1@hotmail.com----sess_token_alpha_12345678901234567890\n"
                "ext2@hotmail.com|pw|sess_token_beta_12345678901234567890\n"
                "sess_token_gamma_raw_123456789012345678901234567890\n"
            )
            assert len(ext) == 3, ext
            assert ext[0]["email"] == "ext1@hotmail.com" and ext[0]["session_token"].startswith("sess_token_alpha")
            assert ext[1]["email"] == "ext2@hotmail.com" and ext[1]["session_token"].startswith("sess_token_beta")
            assert ext[2]["email"] == "ext_3@external.local"

            codes = cross_invite.parse_target_codes("https://muse.ai/?invite=MUSE-AAA-111\nMUSE-BBB-222\n")
            assert codes == ["MUSE-AAA-111", "MUSE-BBB-222"], codes

            # 2) Seed 2 DB accounts
            db.save_registered({"email": "a@hotmail.com", "session_token": "sess_a", "status": "activated", "own_code": "CODE-A"})
            db.save_registered({"email": "b@hotmail.com", "session_token": "sess_b", "status": "activated"})

            def fake_inspect(cred, **kwargs):
                em = cred["email"]
                code = "CODE-A" if em == "a@hotmail.com" else ("CODE-B" if em == "b@hotmail.com" else "CODE-EXT1")
                return {
                    "ok": True,
                    "status": "live",
                    "own_code": code,
                    "session_token": cred.get("session_token") or "",
                    "invite_info": {
                        "invite_state": "ELIGIBLE",
                        "max_uses": 30,
                        "use_count": 0,
                        "uses_remaining": 30,
                        "has_redeemed_invite_code": False,
                        "reward_title": "Bonus Tokens",
                        "reward_body": "Invite friends to earn extra credits",
                    },
                }

            redeem_calls = []

            def fake_redeem(cred, code, **kwargs):
                em = cred["email"]
                redeem_calls.append((em, code))
                own = "CODE-A" if em == "a@hotmail.com" else ("CODE-B" if em == "b@hotmail.com" else "CODE-EXT1")
                return {
                    "ok": True,
                    "reason": "redeemed",
                    "own_code": own,
                    "vm_id": "vm-1",
                    "session_token": cred.get("session_token") or "",
                    "invite_info": {"max_uses": 30, "use_count": 0, "uses_remaining": 30, "has_redeemed_invite_code": True},
                }

            with patch("webui.cross_invite.fetch_account_invite_info", side_effect=fake_inspect), \
                 patch("webui.cross_invite.redeem_registered_account", side_effect=fake_redeem):
                insp = cross_invite.inspect_accounts_invite(
                    emails=["a@hotmail.com"],
                    raw_text="ext1@hotmail.com----sess_ext1_12345678901234567890",
                    save_external=True,
                    auto_pool_own_code=True,
                )
                assert len(insp["items"]) == 2 and insp["pooled_new"] == 2, insp
                assert db.get_registered("ext1@hotmail.com")["own_code"] == "CODE-EXT1"

                ctrl = cross_invite.CrossInviteController()
                st = ctrl.start({
                    "mode": "ring",
                    "emails": ["a@hotmail.com", "b@hotmail.com"],
                    "delay_seconds": 0,
                    "auto_pool_own_code": True,
                })
                assert st["ok"] is True
                for _ in range(50):
                    if ctrl.snapshot()["state"] == "stopped":
                        break
                    _time.sleep(0.05)
                snap = ctrl.snapshot()
                assert snap["state"] == "stopped" and snap["redeemed"] == 2 and snap["failed"] == 0, snap
                # Verify ring crossed: a redeemed CODE-B and b redeemed CODE-A
                assert ("a@hotmail.com", "CODE-B") in redeem_calls, redeem_calls
                assert ("b@hotmail.com", "CODE-A") in redeem_calls, redeem_calls
                assert db.get_registered("b@hotmail.com")["used_invite_code"] == "CODE-A"

                # Test 1-click include_all_unredeemed parallel 3-account ring (2B each)
                db.save_registered({"email": "r1@peemail.top", "session_token": "s_r1", "status": "activated"})
                db.save_registered({"email": "r2@peemail.top", "session_token": "s_r2", "status": "activated"})
                db.save_registered({"email": "r3@peemail.top", "session_token": "s_r3", "status": "activated"})
                # Exclude 7/10 account automatically
                db.save_registered({"email": "r7@peemail.top", "session_token": "s_r7", "status": "registered_unactivated"})

                def fake_inspect_ring(cred, **kwargs):
                    em = cred["email"]
                    code = f"CODE-{em.split('@')[0].upper()}"
                    return {
                        "ok": True, "status": "live", "own_code": code,
                        "session_token": cred.get("session_token") or "",
                        "invite_info": {"max_uses": 30, "use_count": 0, "uses_remaining": 30, "has_redeemed_invite_code": False},
                    }

                def fake_redeem_ring(cred, code, **kwargs):
                    em = cred["email"]
                    own = f"CODE-{em.split('@')[0].upper()}"
                    return {
                        "ok": True, "reason": "redeemed", "own_code": own, "vm_id": "vm-r",
                        "session_token": cred.get("session_token") or "",
                        "invite_info": {"max_uses": 30, "use_count": 0, "uses_remaining": 30, "has_redeemed_invite_code": True},
                    }

                with patch("webui.cross_invite.fetch_account_invite_info", side_effect=fake_inspect_ring), \
                     patch("webui.cross_invite.redeem_registered_account", side_effect=fake_redeem_ring):
                    st_all = ctrl.start({
                        "mode": "ring",
                        "include_all_unredeemed": True,
                        "concurrency": 3,
                        "delay_seconds": 0,
                        "auto_pool_own_code": False,
                    })
                    assert st_all["ok"] is True and st_all["total"] == 4, st_all
                    for _ in range(50):
                        if ctrl.snapshot()["state"] == "stopped":
                            break
                        _time.sleep(0.05)
                    snap_all = ctrl.snapshot()
                    assert snap_all["redeemed"] == 4 and snap_all["failed"] == 0, snap_all
                    r1_row = [x for x in db.list_registered(limit=10) if x["email"] == "r1@peemail.top"][0]
                    assert r1_row["status"] == "redeemed" and r1_row["invite_info"]["use_count"] == 1, r1_row
            print("[PASS] cross_invite_mock")
        finally:
            db.close_connections()
            db.DB_PATH = orig_db
            db._invite_inflight.clear()


def test_nordvpn_rotator_and_autoloop_mock():
    import time as _time
    from webui import auto_loop, db, nordvpn

    assert nordvpn.COUNTRY_IDS == {"TW": 211, "HK": 97, "NZ": 156}
    assert nordvpn.parse_countries("nz, TW, invalid, hk") == ["NZ", "TW", "HK"]
    rot = nordvpn.NordVPNRotator(
        ["TW", "NZ"],
        nodes=[
            {"name": "Taiwan #214", "cc": "TW", "station": "1.1.1.1", "load": 5},
            {"name": "Taiwan #215", "cc": "TW", "station": "1.1.1.2", "load": 6},
            {"name": "New Zealand #92", "cc": "NZ", "station": "2.2.2.2", "load": 7},
        ],
    )
    cli_calls = []

    def fake_cli(exe, args):
        cli_calls.append(args)

    with patch("webui.nordvpn._sleep_interruptible", return_value=True):
        # First node returns host IP initially, then valid TW IP
        probes = iter([
            {"ip": "116.96.44.167", "cc": "VN", "city": "Hanoi"},
            {"ip": "187.15.122.100", "cc": "TW", "city": "Taipei"},
        ])
        st1 = rot.rotate_next(
            host_ip="116.96.44.167",
            cli_runner=fake_cli,
            exit_probe=lambda: next(probes),
        )
        assert st1.node == "Taiwan #214" and st1.ip == "187.15.122.100" and st1.cc == "TW", st1
        assert cli_calls == [["-d"], ["-c", "-n", "Taiwan #214"]], cli_calls

    with tempfile.TemporaryDirectory() as tmp:
        orig_db = db.DB_PATH
        try:
            db.DB_PATH = Path(tmp) / "test_nord_auto.db"
            db.init_db()
            db.set_setting("mail_source", "peemail")
            db.set_setting("peemail_api_url", "https://peemail.top")

            ctrl = auto_loop.AutoLoopController()
            rotated_nodes = [
                nordvpn.NordRotationState(node="Taiwan #215", ip="187.15.122.102", cc="TW", city="Taipei"),
                nordvpn.NordRotationState(node="New Zealand #92", ip="180.149.231.146", cc="NZ", city="Auckland"),
            ]
            rot_idx = {"i": 0}
            fake_rot_inst = nordvpn.NordVPNRotator(["TW", "NZ"], live_fetch=False)

            def fake_rotate_next(**kwargs):
                st = rotated_nodes[rot_idx["i"]]
                rot_idx["i"] += 1
                fake_rot_inst.state = st
                return st

            fake_rot_inst.rotate_next = fake_rotate_next

            run_seq = {"n": 0}
            active_ip = {"ip": "187.15.122.100"}

            def fake_start_reg(account, run_options):
                run_seq["n"] += 1
                rid = f"run-{run_seq['n']}"
                db.create_run(rid, account["email"], str(Path(tmp) / f"{rid}.log"))
                # On run #2 on node 1, simulate a 403 block on Taiwan #215? Better: succeed 2 on initial,
                # then fail run #3 with 403 on Taiwan #215 to test automatic rotation on 403, then succeed 2 on NZ #92.
                if run_seq["n"] == 3:
                    db.finish_run(
                        rid,
                        "failed",
                        error='register-completion 403: {"type":"registrationBlocked"}',
                        category="server_rejected",
                        stage="completion",
                        email=account["email"],
                    )
                else:
                    db.finish_run(rid, "done", stage="wake", email=account["email"])
                return rid

            with patch("webui.auto_loop.nordvpn.NordVPNRotator", return_value=fake_rot_inst), \
                 patch("webui.auto_loop.nordvpn.get_exit_info", return_value={"ip": "187.15.122.100", "cc": "TW", "city": "Taipei"}), \
                 patch("webui.auto_loop.registrar.start_registration", side_effect=fake_start_reg):
                res = ctrl.start({
                    "concurrency": 1,
                    "max_per_ip": 2,
                    "target_count": 4,
                    "cool_down_seconds": 0,
                    "stop_on_reject": True,
                    "nordvpn_rotate": True,
                    "nordvpn_countries": "TW,NZ",
                })
                assert res["ok"] is True, res
                for _ in range(120):
                    if ctrl.status()["state"] == "stopped":
                        break
                    _time.sleep(0.05)
                snap = ctrl.status()
                assert snap["state"] == "stopped", snap
                assert snap["registered_ok"] == 4, snap
                assert snap["registered_fail"] == 1, snap
                assert snap["ip_switches"] == 2, snap
                assert snap["nordvpn"]["node"] == "New Zealand #92", snap

            # Kiểm tra nhớ cursor & IP/node xấu xuyên suốt các lần khởi tạo lại + ưu tiên node mới số cao
            ordered = sorted(
                [
                    {"name": "Taiwan #214", "cc": "TW", "station": "10.0.0.1", "load": 5},
                    {"name": "Taiwan #252", "cc": "TW", "station": "10.0.0.2", "load": 15},
                    {"name": "Taiwan #251", "cc": "TW", "station": "10.0.0.3", "load": 25},
                ],
                key=nordvpn._node_sort_key,
            )
            assert [x["name"] for x in ordered] == ["Taiwan #252", "Taiwan #251", "Taiwan #214"], ordered

            nordvpn.reset_nord_memory()
            r_p1 = nordvpn.NordVPNRotator(["TW"], nodes=ordered, persist=True)
            pick1 = r_p1.next_node()
            assert pick1["name"] == "Taiwan #252"
            r_p1.mark_bad("Taiwan #252", "10.0.0.2")

            # Khởi tạo lại NordVPNRotator (giả lập bấm Dừng -> Bắt đầu lại hoặc mở lại app)
            r_p2 = nordvpn.NordVPNRotator(["TW"], nodes=ordered, persist=True)
            pick2 = r_p2.next_node()
            assert pick2["name"] == "Taiwan #251"
            assert r_p2.is_ip_bad("10.0.0.2") is True

            # Kiểm tra resume() ép xoay node mới thay vì chạy lại IP vừa tạm dừng
            ctrl_res = auto_loop.AutoLoopController()
            ctrl_res._nordvpn_rotate = True
            ctrl_res._state = auto_loop.AutoLoopState.PAUSED
            ctrl_res._pause_event.set()
            ctrl_res._nord_rotator = r_p2
            r_p2.state = nordvpn.NordRotationState(node="Taiwan #251", ip="10.0.0.3", cc="TW")
            res_out = ctrl_res.resume()
            assert res_out["ok"] is True
            assert ctrl_res._nord_rotate_needed is True
            assert r_p2.is_ip_bad("10.0.0.3") is True

            # Kiểm tra thống kê IP, lịch sử đổi node & quốc gia trong db.get_ip_stats()
            hid = db.log_nord_switch("Taiwan #252", "187.15.122.99", "TW", "Taipei", "Test switch")
            db.bump_nord_history(hid, "fail", "403 registrationBlocked")
            db.bump_nord_history(hid, "ok")
            db.create_run("r_stat_1", "bad@peemail.top", "r1.log")
            db.finish_run("r_stat_1", "failed", "403 registrationBlocked", category="server_rejected", stage="completion", ip="187.15.122.99", cc="TW", node="Taiwan #252")
            ip_st = db.get_ip_stats(limit=20)
            assert ip_st["nord_history"] and ip_st["nord_history"][0]["fail_count"] == 1 and ip_st["nord_history"][0]["ok_count"] == 1
            assert ip_st["country_summary"] and ip_st["country_summary"][0]["cc"] == "TW"
            assert any(x["ip"] == "187.15.122.99" and x["fail"] >= 1 for x in ip_st["top_bad_ips"])

            nordvpn.reset_nord_memory()
            print("[PASS] nordvpn_rotator_and_autoloop_mock")
        finally:
            db.close_connections()
            db.DB_PATH = orig_db


def test_pia_rotator_and_autoloop_mock():
    from webui import auto_loop, db, piavpn
    import time as _time

    with tempfile.TemporaryDirectory() as tmp:
        orig_db = db.DB_PATH
        db.close_connections()
        db.DB_PATH = Path(tmp) / "test_pia.db"
        db.init_db()
        try:
            piavpn.reset_pia_memory()
            seq = [
                {"ip": "192.253.210.91", "cc": "TW", "city": "Taipei"},
                {"ip": "192.253.210.167", "cc": "TW", "city": "Taipei"},
            ]
            idx = {"i": 0}

            def fake_cli(_exe, _args):
                return (0, "", "")

            def fake_probe():
                item = seq[min(idx["i"], len(seq) - 1)]
                idx["i"] += 1
                return dict(item)

            rot = piavpn.PIARotator(["taiwan", "tw-streaming-optimized"])
            s1 = rot.rotate_next(cli_runner=fake_cli, exit_probe=fake_probe)
            assert s1.ip == "192.253.210.91" and s1.node == "PIA: taiwan", s1
            rot.mark_bad(s1.node, s1.ip)
            assert rot.is_ip_bad("192.253.210.91") is True

            # Reset probe to yield the bad IP once, then the clean IP
            idx["i"] = 0
            s2 = rot.rotate_next(cli_runner=fake_cli, exit_probe=fake_probe)
            assert s2.ip == "192.253.210.167" and s2.node == "PIA: tw-streaming-optimized", s2

            db.save_mail_config({"mail_source": "mail_tm"})
            assert db.get_mail_config()["mail_source"] == "mail_tm"

            ctrl = auto_loop.AutoLoopController()
            reg_calls = {"n": 0}
            disconnected = {"n": 0}

            def fake_start_reg(account, options):
                reg_calls["n"] += 1
                rid = f"pia-run-{reg_calls['n']}"
                db.create_run(rid, account["email"], f"{rid}.log")
                db.finish_run(rid, "done", ip="192.253.210.99", cc="TW", node="PIA: taiwan")
                return rid

            def fake_rotate_next(self, **_kw):
                self.state = piavpn.nordvpn.NordRotationState(
                    node="PIA: taiwan", ip="192.253.210.99", cc="TW", city="Taipei"
                )
                return self.state

            with patch.object(piavpn.PIARotator, "rotate_next", fake_rotate_next), \
                 patch("webui.auto_loop.piavpn.is_pia_connected", return_value=(False, "")), \
                 patch("webui.auto_loop.piavpn.disconnect_pia", side_effect=lambda **_k: disconnected.__setitem__("n", disconnected["n"] + 1)), \
                 patch("webui.auto_loop.registrar.start_registration", side_effect=fake_start_reg):
                res = ctrl.start({
                    "concurrency": 1,
                    "max_per_ip": 2,
                    "target_count": 2,
                    "cool_down_seconds": 0,
                    "stop_on_reject": True,
                    "nordvpn_rotate": True,
                    "vpn_provider": "pia",
                    "pia_regions": "taiwan,tw-streaming-optimized",
                })
                assert res["ok"] is True, res
                for _ in range(100):
                    if ctrl.status()["state"] == "stopped":
                        break
                    _time.sleep(0.05)
                snap = ctrl.status()
                assert snap["state"] == "stopped", snap
                assert snap["registered_ok"] == 2, snap
                assert snap["nordvpn"]["provider"] == "pia", snap
                assert disconnected["n"] >= 1, disconnected

            piavpn.reset_pia_memory()
            print("[PASS] pia_rotator_and_autoloop_mock")
        finally:
            db.close_connections()
            db.DB_PATH = orig_db


def main():
    test_mail_provider_otp_formats()
    test_peemail_provider_mock()
    test_mail_tm_provider_mock()
    test_zioproxy_integration_mock()
    test_db_and_fastapi_routes()
    test_muse_flow_end_to_end_mock()
    test_cross_invite_mock()
    test_nordvpn_rotator_and_autoloop_mock()
    test_pia_rotator_and_autoloop_mock()
    print("WebUI 全链路冒烟通过 9/9")


if __name__ == "__main__":
    main()
