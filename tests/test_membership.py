import base64
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import pytest

from app.auth import membership as m, service, store
from app.config import settings
from app.routers.v1 import membership as api

ROOT = "/api/v1"


@pytest.fixture()
def members(client, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "userdb_path", tmp_path / "members.db")
    monkeypatch.setattr(settings, "stream_events_path", tmp_path / "events.jsonl")
    users = [service.register(f"{i}@example.com", "test-user-123") for i in range(3)]
    db = store.get_conn()
    db.execute("UPDATE users SET role='admin' WHERE email='0@example.com'")
    db.commit()
    db.close()
    return [({"Authorization": "Bearer " + u["token"]}, u["user"]["id"]) for u in users]


def test_levels(client, members):
    (admin, _), (auth, uid), (other, _) = members
    user = service.login("1@example.com", "test-user-123")["user"]
    assert user["level"] == "trial" and service._trial_days() == 7
    assert client.get(ROOT+"/admin/membership", headers=auth).status_code == 403
    assert client.post(ROOT+"/data/update", headers=auth, json={"kind":"valuation"}).status_code == 403
    url = ROOT+"/admin/membership"
    cat = client.get(url, headers=admin).json()["catalog"]
    cat["levels"].append({"id":"lite","name":"基础","features":["monitor"]})
    assert client.put(url, json=cat, headers=admin).status_code == 200
    assert client.put(ROOT+f"/admin/users/{uid}/window", headers=admin, json={"level":"lite"}).status_code == 200
    assert service.get_user(uid)["features"] == ["monitor"]
    assert client.get(ROOT+"/market/mainforce", headers=auth).status_code == 403
    assert client.get(ROOT+"/me/monitor/tasks", headers=auth).status_code == 200
    assert client.get(ROOT+"/me/resonance", headers=auth).status_code == 403
    assert client.get(ROOT+"/auth/me", headers=other).json()["level"] == "trial"
    cat["levels"][-1]["features"] = []
    client.put(url, json=cat, headers=admin)
    assert client.get(ROOT+"/me/monitor/tasks", headers=auth).status_code == 403
    assert not service.can_use(uid, "monitor")
    assert not service.can_use("missing", "monitor")
    code = service.generate_codes()[0]["code"]
    with pytest.raises(service.AuthError):
        service.redeem_license(uid, code)
    assert service.redeem_license(members[2][1], code)["tier"] == "pro"
    assert client.get(ROOT+"/me/monitor/tasks", headers=other).status_code == 200
    assert client.post(ROOT+"/membership/orders", json=cat["plans"][0],headers=auth).status_code == 503


def test_calendar():
    for count, expected in [(1,"2024-02-29"), (3,"2024-04-30"), (12,"2025-01-31")]:
        p = m.Plan(id="pro", name="月卡", level="pro", unit="month", quantity=count, cents=1)
        assert m.extend(datetime(2024,1,31),p).date().isoformat()==expected


def test_payment_callback(client, members, tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    from cryptography.hazmat.primitives import serialization as pem, hashes
    from cryptography.hazmat.primitives.asymmetric import rsa, padding
    app = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pay = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private, public = tmp_path/"a", tmp_path/"b"
    private.write_bytes(app.private_bytes(pem.Encoding.PEM, pem.PrivateFormat.PKCS8, pem.NoEncryption()))
    public.write_bytes(pay.public_key().public_bytes(pem.Encoding.PEM,pem.PublicFormat.SubjectPublicKeyInfo))
    for k,v in dict(alipay_app_id="app", alipay_seller_id="123", alipay_private_key_path=str(private),
                    alipay_public_key_path=str(public), alipay_notify_url="https://example.org/pay",
                    admin_seed=False).items():
        monkeypatch.setattr(settings,k,v)
    monkeypatch.setattr(settings,"jwt_secret","unit-test-only-" * 4)
    assert api.ready()
    for i, (_, uid) in enumerate(members):
        members[i] = ({"Authorization":"Bearer "+service.issue_token(uid, f"{i}@example.com","pro","user")},uid)
    (admin,_),(auth,uid),(other,_)=members
    cat=client.get(ROOT+"/admin/membership",headers=admin).json()["catalog"]
    cat["plans"][0].update(enabled=True,cents=990)
    client.put(ROOT+"/admin/membership",headers=admin,json=cat)
    url=ROOT+"/membership/orders"
    assert client.post(url,headers=admin,json=cat["plans"][0]).status_code==403
    def order(price):
        return client.post(url,headers=auth,json={**cat["plans"][0],"cents":price})
    assert order(1).status_code==422
    assert client.post(url,headers=auth,json={**cat["plans"][0],"quantity":42}).status_code==422
    bill=order(990).json()
    assert order(990).json()["id"]==bill["id"]
    f={k:v[0] for k,v in parse_qs(urlparse(bill["url"]).query).items()}
    sig=base64.b64decode(f.pop("sign"))
    app.public_key().verify(sig,api.canonical(f),padding.PKCS1v15(),hashes.SHA256())
    assert client.get(url,headers=other).json()==[]
    callback=ROOT+"/membership/alipay/notify"
    def send(**changes):
        f=dict(app_id="app",seller_id="123",out_trade_no=bill["id"],trade_no="trade",
               total_amount="9.90",trade_status="TRADE_SUCCESS")
        f.update(changes)
        f["sign"]=base64.b64encode(pay.sign(api.canonical(f),padding.PKCS1v15(),hashes.SHA256())).decode()
        f["sign_type"]="RSA2"
        return client.post(callback,data=f).text
    assert send(total_amount="0.01")=="failure"
    assert send(seller_id="bad")=="failure"
    assert client.post(callback,data={"sign_type":"RSA2","sign":"invalid"}).text=="failure"
    assert service.get_user(uid)["level"]=="trial"
    cat["plans"][0].update(cents=999,quantity=2)
    client.put(ROOT+"/admin/membership",headers=admin,json=cat)
    assert send()=="success"
    exp=service.get_user(uid)["pro_expires_at"]
    assert (datetime.fromisoformat(exp)-datetime.now()).days==13
    assert send()=="success" and service.get_user(uid)["pro_expires_at"]==exp
    assert send(trade_no="other")=="failure"
    assert client.get(url,headers=auth).json()[0]["status"]=="paid"
    bill=order(999).json()
    assert send(total_amount="9.99")=="failure"
    assert send(total_amount="9.99",trade_no="two")=="success"
    assert (datetime.fromisoformat(service.get_user(uid)["pro_expires_at"])-datetime.fromisoformat(exp)).days==2
