from gpiozero import MCP3008
import time

fsr = MCP3008(channel=0)
while True:
    print(round(fsr.value*100))
    time.sleep(0.1)
    