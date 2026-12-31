import io, sys, json
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
auto = json.load(open('tools/_auto_fix.json', encoding='utf-8'))
cur = open(r'ui/main_window.py', encoding='utf-8').read().splitlines()
for k, v in auto.items():
    i = int(k)
    print(i + 1)
    print(' C:', cur[i])
    print(' H:', v)
