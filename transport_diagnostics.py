"""Delivery diagnostics for tutorial requests."""
import time
from threading import Lock


def reliability_label(code):
    """Format the sender's recorded value, including snapshots from older workers."""
    if type(code) is not int:
        return ""
    return {2: "RELIABLE (2)", 3: "RELIABLE_ORDERED (3)"}.get(code, str(code))


class TutorialTransportDiagnostics:
    def __init__(self):
        self.lock = Lock()
        self.records = {}
        self.cinematic = {}
        self.watched = {}

    @staticmethod
    def timestamp():
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def mark(self, name, field, value=None):
        with self.lock:
            self.records.setdefault(name, {})[field] = self.timestamp() if value is None else value

    def cinematic_update(self, data):
        with self.lock:
            if data.get("o") == 1:
                self.cinematic = {"name": str(data.get("ur", ""))[:120], "opened_at": self.timestamp()}
            elif data.get("c") == 1:
                self.cinematic["closed_event_at"] = self.timestamp()

    def clear(self):
        with self.lock:
            self.records.clear()
            self.cinematic.clear()
            self.watched.clear()

    def begin_kiosk(self):
        """Forget only earlier kiosk receipts, without marking any new requests."""
        with self.lock:
            self.records = {k: v for k, v in self.records.items() if not k.startswith("kiosk_")}
            self.watched = {k: v for k, v in self.watched.items() if not v.startswith("kiosk_")}

    def watch(self, payload, name):
        with self.lock:
            self.watched[payload] = name
            self.records[name] = {"requested_at": self.timestamp()}

    def snapshot(self):
        with self.lock:
            return {"packets": {key: dict(value) for key, value in self.records.items()},
                    "cinematic_events": dict(self.cinematic)}

    def attach(self, protocol, payloads):
        previous_sent = protocol.on_send_packet
        previous_ack = protocol._remove_pending

        def sent(data, meta):
            with self.lock:
                for entry in meta.get("entries", ()):
                    payload = entry.get("original_payload")
                    name = self.watched.get(payload) or payloads.get(payload)
                    if name is None:
                        continue
                    number = entry.get("message_number")
                    record = self.records.setdefault(name, {})
                    if meta.get("is_resend"):
                        if record.get("message_number") == number and "transport_at" in record:
                            record["resends"] += 1
                        continue
                    record.update(transport_at=self.timestamp(), message_number=number,
                                  reliability=entry.get("reliability"), resends=0, ack_at=None)
            if previous_sent is not None:
                previous_sent(data, meta)

        def ack(number):
            was_pending = number in protocol.pending_acks
            result = previous_ack(number)
            if was_pending:
                with self.lock:
                    for record in self.records.values():
                        if record.get("message_number") == number and "transport_at" in record and not record.get("ack_at"):
                            record["ack_at"] = self.timestamp()
            return result

        protocol.on_send_packet = sent
        protocol._remove_pending = ack
