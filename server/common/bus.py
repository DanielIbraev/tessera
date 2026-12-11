"""MQTT helpers. Every process talks to the broker the same way.

Topics:
  tessera/detections/<sensor_type>   raw detections from sensors
  tessera/tracks                     fused tracks with trust (2 per second)
  tessera/alerts                     alerts as they happen
"""

from __future__ import annotations

import json
import os

DETECTIONS = "tessera/detections/#"
TRACKS = "tessera/tracks"
ALERTS = "tessera/alerts"


def detection_topic(det: dict) -> str:
    return f"tessera/detections/{det['sensor_type']}"


def connect(client_id: str, host: str | None = None, port: int | None = None,
            on_message=None, subscribe: list[str] | None = None):
    """Connect to the broker and start its network thread. Credentials come from the
    MQTT_USER and MQTT_PASSWORD environment variables when set, and MQTT_TLS_CA turns on
    TLS (use port 8883 then)."""
    import paho.mqtt.client as mqtt

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    user = os.getenv("MQTT_USER")
    if user:
        client.username_pw_set(user, os.getenv("MQTT_PASSWORD"))
    ca = os.getenv("MQTT_TLS_CA")  # the broker's CA certificate (scripts/mqtt_setup.sh --tls)
    if ca:
        client.tls_set(ca_certs=ca)  # encrypts, and checks it is really our broker

    def on_connect(c, userdata, flags, reason_code, properties):
        for topic in subscribe or []:
            c.subscribe(topic, qos=0)

    client.on_connect = on_connect
    if on_message is not None:
        client.on_message = lambda c, u, msg: on_message(msg.topic, json.loads(msg.payload))
    client.connect(host or os.getenv("MQTT_HOST", "localhost"),
                   int(port or os.getenv("MQTT_PORT", 1883)), keepalive=30)
    client.loop_start()
    return client


def publish(client, topic: str, payload: dict) -> None:
    """Send one message. A detection gets the contract version ("v") and, on a node with
    a key (TESSERA_NODE_KEY), a signature the server checks (server/common/signing.py)."""
    if topic.startswith("tessera/detections/"):
        from server.common import signing
        payload = {"v": 1, **payload}
        key = signing.node_key()
        if key:
            payload = signing.sign(payload, key)
    client.publish(topic, json.dumps(payload, separators=(",", ":")), qos=0)
