"""A raw Robot Raconteur service for the integration tests: it does not implement com.robotraconteur.device.Device, so
the device manager lists it only with the services (getf_detected_services).

Usage: python raw_service.py NODE_NAME PORT"""

import sys
import threading

import RobotRaconteur as RR

RRN = RR.RobotRaconteurNode.s

ROBDEF = """service experimental.pyri_test_raw

object RawCounter
    property int32 count
    function int32 increment()
end
"""


class RawCounter:
    def __init__(self):
        self._lock = threading.Lock()
        self.count = 0

    def increment(self):
        with self._lock:
            self.count += 1
            return self.count


def main():
    node_name, port = sys.argv[1], int(sys.argv[2])
    with RR.ServerNodeSetup(node_name, port):
        RRN.RegisterServiceType(ROBDEF)
        RRN.RegisterService("raw_counter", "experimental.pyri_test_raw.RawCounter", RawCounter())
        print(f"raw service started: rr+tcp://localhost:{port}?service=raw_counter", flush=True)
        threading.Event().wait()


if __name__ == "__main__":
    main()
