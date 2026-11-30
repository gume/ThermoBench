"""Demo control logic module: a simple thermostat driving the boiler through
the simulator REST API. Stdlib only, so the image needs no pip installs.

Env:
  SIM_URL                         simulator base URL (default http://simulator:8080)
  TB_CONTROL_ROOM / _BOILER       component ids
  TB_CONTROL_SETPOINT / _HYST     room setpoint and hysteresis (K)
  TB_CONTROL_INTERVAL             poll interval (s)
  TB_CONTROL_BOILER_SETPOINT_ON/OFF  boiler setpoints used below/above the band
"""
import json
import os
import time
import urllib.request

SIM = os.environ.get("SIM_URL", "http://simulator:8080")
ROOM = os.environ.get("TB_CONTROL_ROOM", "living")
BOILER = os.environ.get("TB_CONTROL_BOILER", "boiler1")
SETPOINT = float(os.environ.get("TB_CONTROL_SETPOINT", "21.0"))
HYST = float(os.environ.get("TB_CONTROL_HYST", "0.5"))
INTERVAL = float(os.environ.get("TB_CONTROL_INTERVAL", "5"))
SP_ON = float(os.environ.get("TB_CONTROL_BOILER_SETPOINT_ON", "70.0"))
SP_OFF = float(os.environ.get("TB_CONTROL_BOILER_SETPOINT_OFF", "45.0"))


def api(path, payload=None):
    if payload is None:
        with urllib.request.urlopen(SIM + path, timeout=5) as r:
            return json.load(r)
    req = urllib.request.Request(
        SIM + path, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.load(r)


def main():
    print(f"control loop: room={ROOM} boiler={BOILER} setpoint={SETPOINT}±{HYST} "
          f"boiler_sp on={SP_ON} off={SP_OFF} sim={SIM}")
    while True:
        try:
            temp = api(f"/api/components/{ROOM}/sensors")["sensors"]["temperature"]
            cur = api(f"/api/components/{BOILER}/controls")["controls"]["setpoint"]
            if temp < SETPOINT - HYST and cur < SP_ON:
                api(f"/api/components/{BOILER}/controls/setpoint", {"value": SP_ON})
                api(f"/api/components/{BOILER}/controls/on", {"value": True})
                print(f"room {temp:.2f}C < {SETPOINT - HYST}: boiler setpoint -> {SP_ON}, on")
            elif temp > SETPOINT + HYST and cur > SP_OFF:
                api(f"/api/components/{BOILER}/controls/setpoint", {"value": SP_OFF})
                print(f"room {temp:.2f}C > {SETPOINT + HYST}: boiler setpoint -> {SP_OFF}")
        except Exception as e:
            print("control loop error:", e)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
