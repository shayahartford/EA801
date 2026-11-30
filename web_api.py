# HTTP API local do EA801 (MicroPython). Use apenas em rede local confiavel.
# O servidor nao bloqueia: poll() e chamado a cada volta do loop do menu e
# nunca fica parado esperando o navegador, para nao atrasar o motor/sensores.
import socket
import json
import os
import time
import menu

MAX_CLIENTES = 4
MAX_REQUISICAO = 4096
TEMPO_MAXIMO_REQUISICAO_MS = 3000
CAMINHOS_PAGINA = ('web/index.html', '/web/index.html')
ERROS_SEM_DADOS = (11, 35, 10035)  # EAGAIN / EWOULDBLOCK


class Server:
    def __init__(self, status_callback, manual_callback, port=80):
        self.status_callback = status_callback
        self.manual_callback = manual_callback
        self.sock = None
        self.clientes = []  # [socket, bytes_recebidos, inicio_ms]
        s = None
        try:
            s = socket.socket()
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(('0.0.0.0', port))
            s.listen(MAX_CLIENTES)
            s.setblocking(False)
            self.sock = s
            print('Dashboard HTTP ativo na porta', port)
        except Exception as e:
            print('Servidor HTTP nao iniciado:', e)
            if s:
                s.close()

    def poll(self):
        if not self.sock:
            return
        if len(self.clientes) < MAX_CLIENTES:
            try:
                client, _ = self.sock.accept()
                client.setblocking(False)
                self.clientes.append([client, b'', time.ticks_ms()])
            except OSError:
                pass
        for item in list(self.clientes):
            self._atender(item)

    def _atender(self, item):
        client, dados, inicio = item
        try:
            try:
                chunk = client.recv(1024)
            except OSError as e:
                if not e.args or e.args[0] not in ERROS_SEM_DADOS:
                    raise
                chunk = None
            if chunk:
                dados += chunk
                item[1] = dados
                if len(dados) > MAX_REQUISICAO:
                    self._responder(client, '413 Payload Too Large', {'error': 'Requisicao grande demais'})
                elif self._completa(dados):
                    self._route(client, dados)
                else:
                    return
            elif chunk is None or chunk == b'':
                expirou = time.ticks_diff(time.ticks_ms(), inicio) > TEMPO_MAXIMO_REQUISICAO_MS
                if chunk is None and not expirou:
                    return
        except Exception as e:
            print('HTTP:', e)
        self.clientes.remove(item)
        try:
            client.close()
        except OSError:
            pass

    def _completa(self, dados):
        fim = dados.find(b'\r\n\r\n')
        if fim < 0:
            return False
        tamanho = 0
        for linha in dados[:fim].split(b'\r\n')[1:]:
            if linha.lower().startswith(b'content-length:'):
                try:
                    tamanho = int(linha.split(b':', 1)[1])
                except ValueError:
                    pass
        return len(dados) - fim - 4 >= tamanho

    def _cabecalho(self, c, status, content_type, tamanho):
        c.settimeout(2)
        c.sendall((
            'HTTP/1.1 ' + status + '\r\nContent-Type: ' + content_type +
            '\r\nContent-Length: ' + str(tamanho) +
            '\r\nCache-Control: no-store\r\nConnection: close'
            '\r\nAccess-Control-Allow-Origin: *'
            '\r\nAccess-Control-Allow-Methods: GET, POST, OPTIONS'
            '\r\nAccess-Control-Allow-Headers: Content-Type\r\n\r\n').encode())

    def _send(self, c, status, content_type, body):
        if isinstance(body, str):
            body = body.encode()
        self._cabecalho(c, status, content_type, len(body))
        if body:
            c.sendall(body)

    def _responder(self, c, status, objeto):
        self._send(c, status, 'application/json', json.dumps(objeto))

    def _enviar_pagina(self, c):
        for caminho in CAMINHOS_PAGINA:
            try:
                tamanho = os.stat(caminho)[6]
            except OSError:
                continue
            # Envia em blocos para poupar a memoria do Pico.
            with open(caminho, 'rb') as f:
                self._cabecalho(c, '200 OK', 'text/html; charset=utf-8', tamanho)
                while True:
                    bloco = f.read(512)
                    if not bloco:
                        return
                    c.sendall(bloco)
        self._send(c, '404 Not Found', 'text/plain', 'web/index.html nao encontrado na placa')

    def _route(self, c, request):
        head, body = request.split(b'\r\n\r\n', 1)
        first = head.split(b'\r\n')[0].decode().split()
        if len(first) < 2:
            self._send(c, '400 Bad Request', 'text/plain', 'Request invalida')
            return
        method, path = first[0], first[1].split('?', 1)[0]
        if method == 'OPTIONS':
            self._send(c, '204 No Content', 'text/plain', '')
        elif method == 'GET' and path in ('/', '/index.html'):
            self._enviar_pagina(c)
        elif method == 'GET' and path == '/api/status':
            try:
                self._responder(c, '200 OK', self.status_callback())
            except Exception as e:
                print('Erro no status:', e)
                self._responder(c, '500 Internal Server Error', {'error': str(e)})
        elif method == 'POST':
            try:
                data = json.loads(body.decode() or '{}')
                if not isinstance(data, dict):
                    raise ValueError
            except ValueError:
                self._responder(c, '400 Bad Request', {'error': 'JSON invalido'})
                return
            self._post(c, path, data)
        else:
            self._send(c, '404 Not Found', 'text/plain', 'Rota inexistente')

    def _post(self, c, path, data):
        if path == '/api/manual/start':
            ok = bool(self.manual_callback(True))
            self._responder(c, '200 OK' if ok else '409 Conflict',
                            {'ok': ok, 'message': 'Inicio aceito' if ok else 'Inicio recusado pelo firmware'})
        elif path == '/api/manual/stop':
            self.manual_callback(False)
            self._responder(c, '200 OK', {'ok': True})
        elif path == '/api/settings/quantity':
            value = data.get('quantity')
            if value not in ('Pouco', 'Medio', 'Muito'):
                self._responder(c, '400 Bad Request', {'error': 'Quantidade invalida'})
                return
            menu.quantidade_atual = value
            self._responder(c, '200 OK', {'ok': True, 'quantity': value})
        elif path == '/api/schedule':
            updated = []
            for key in menu.chaves_refeicao:
                value = data.get(key)
                if not isinstance(value, list) or len(value) != 2:
                    continue
                h, m = value
                if not isinstance(h, int) or not isinstance(m, int) or h < 0 or h > 23 or m < 0 or m > 59:
                    continue
                if tuple(menu.horarios[key]) != (h, m):
                    menu.horarios[key][0] = h
                    menu.horarios[key][1] = m
                    menu.versoes_horario[key] += 1
                    updated.append(key)
                    # So mexe na tela de edicao para o horario que mudou.
                    menu.horarios_edicao[key] = [h, m]
            self._responder(c, '200 OK', {'ok': True, 'updated': updated})
        else:
            self._responder(c, '404 Not Found', {'error': 'Rota desconhecida'})

    def close(self):
        for item in self.clientes:
            item[0].close()
        self.clientes = []
        if self.sock:
            self.sock.close()
            self.sock = None
