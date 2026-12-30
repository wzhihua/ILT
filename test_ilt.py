import time
import serial

PORT = "/dev/cu.usbserial-TI8YBE731"

for baud in [115200, 9600, 38400, 57600]:
    for dtr_rts in [False, True]:
        try:
            with serial.Serial(
                port=PORT,
                baudrate=baud,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=0.5,
                xonxoff=False,
                rtscts=False,
                dsrdtr=False,
            ) as ser:
                ser.dtr = dtr_rts
                ser.rts = dtr_rts
                time.sleep(0.3)
                ser.reset_input_buffer()

                # 先发空回车唤醒
                ser.write(b"\r")
                ser.flush()
                time.sleep(0.2)

                # 按 ILT 要求逐字符发送 getmodelname\r
                for b in b"getmodelname\r":
                    ser.write(bytes([b]))
                    ser.flush()
                    time.sleep(0.05)

                time.sleep(0.3)
                resp = ser.read_all()
                print(f"波特率={baud:6d} | DTR/RTS={str(dtr_rts):5s} -> 返回: {resp!r}")
                if resp:
                    print(">>> 成功收到响应！记住这组参数。")
        except Exception as e:
            print(f"波特率={baud:6d} | DTR/RTS={str(dtr_rts):5s} -> 出错: {e}")