import socket
for host in ("192.168.1.101", "192.168.1.102", "192.168.1.233", "192.168.1.1"):
    s = socket.socket()
    s.settimeout(3)
    try:
        s.connect((host, 5025))
        print(host, "OK")
    except Exception as e:
        print(host, type(e).__name__, e)
    finally:
        s.close()
