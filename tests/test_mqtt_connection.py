from __future__ import annotations

import pytest

from ha_state_archive.mqtt import publish_audit_mqtt as pub

ENV = 'MQTT_HOST="h"\nMQTT_PORT="8883"\nMQTT_USERNAME="u"\nMQTT_PASSWORD="p"\n'


class FakeClient:
    code = 0

    def __init__(self, *_):
        self.tls = None

    def username_pw_set(self, *_): pass
    def tls_set(self, ca_certs=None): self.tls = ca_certs or "system"
    def connect(self, *_, **__): pass
    def loop_start(self): self.on_connect(self, None, None, self.code)
    def loop_stop(self): pass
    def disconnect(self): pass


@pytest.fixture
def client(monkeypatch):
    for key in ("MQTT_TLS", "MQTT_CA_FILE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(pub.mqtt, "Client", FakeClient)
    monkeypatch.setattr(FakeClient, "code", 0)


def config(tmp_path, extra=""):
    path = tmp_path / "mqtt.env"
    path.write_text(ENV + extra)
    return pub.load_mqtt_config(str(path))


def test_refusal_is_not_a_timeout(client, tmp_path, monkeypatch):
    monkeypatch.setattr(FakeClient, "code", 5)
    with pytest.raises(RuntimeError, match="refused: rc=5"):
        pub.mqtt_connect(config(tmp_path))


def test_tls_is_explicit(client, tmp_path):
    assert pub.mqtt_connect(config(tmp_path)).tls is None
    assert pub.mqtt_connect(config(tmp_path, 'MQTT_TLS="true"\n')).tls == "system"
    assert pub.mqtt_connect(
        config(tmp_path, 'MQTT_TLS="true"\nMQTT_CA_FILE="/ca.pem"\n')).tls == "/ca.pem"
    with pytest.raises(ValueError):
        config(tmp_path, 'MQTT_TLS="yes"\n')


def test_malformed_line_is_reported_without_its_content(client, tmp_path, capsys):
    config(tmp_path, "MQTT_PASSWORD=s3cr3t\n")
    err = capsys.readouterr().err
    assert "line 5 ignored" in err and "s3cr3t" not in err


def test_publication_is_bounded_in_time():
    class Info:
        def wait_for_publish(self, timeout=None):
            assert timeout
        def is_published(self): return False
    class Client:
        def publish(self, *_, **__): return Info()
    assert pub.mqtt_publish_sync(Client(), "t", "{}", 1) is False
