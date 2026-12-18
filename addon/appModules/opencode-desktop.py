# -*- coding: utf-8 -*-
# Copyright (c) 2026 Jorge Amaral (autoria original do complemento OpenCode NVDA)
# SPDX-License-Identifier: GPL-2.0-or-later
# This program is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 2 of the License, or (at your option) any later version.
# See the LICENSE file for the full license text.
"""OpenCode Desktop (Rune 2.x): camada de acessibilidade para o NVDA.

O OpenCode Desktop 2.x expõe a conversa através de UI Automation: a cronologia
(`timeline`) suporta TextPattern e os grupos de mensagens, atividades e botões
continuam visíveis na árvore. Este complemento usa primeiro essa árvore:
  * cursor TextInfo linha a linha para ler o texto da conversa;
  * botões incorporados (ExpandCollapse) intercalados por geometria da linha,
    com descoberta limitada e em cache (sem pesquisas da árvore a cada tecla);
  * instantâneo dos grupos UIA visíveis como alternativa quando não há texto;
  * cliente da API HTTP local para extras (enviar, estado, sessões, copiar) e
    como cronologia virtual de recurso quando a árvore não está disponível.

Estrutura do módulo:
  * OpenCodeAPI      - descoberta do servidor local e cliente HTTP.
  * funções puras    - limpeza de texto, construção de itens, resumos.
  * AppModule        - comandos de teclado, navegação UIA e API.
"""

import base64
import functools
import hashlib
import ipaddress
import json
import math
import os
import re
import sys
import time
import threading
import traceback
import urllib.parse

import api
import appModuleHandler
import controlTypes
import core
import speech
import textInfos
import ui
import UIAHandler

ADDON_VERSION = "2.2.0"
POLL_MS = 1500
FETCH_TIMEOUT = 3
# O servidor recusa pedidos com limite acima de 200.
MESSAGES_PER_PAGE = 200
MAX_MESSAGE_PAGES = 10
SESSIONS_LIMIT = 200
MAX_SPEECH = 320
MAX_TOOL_INPUT = 160
MAX_TOOL_OUTPUT = 600
STATE_DIRNAME = os.path.join(".local", "state", "opencode")
CONFIG_DIRNAME = os.path.join(".config", "opencode")
SERVICE_FILE = "service.json"
EXPAND_COLLAPSE_PATTERN_ID = 10005

# Textos novos ou alterados nesta versão, disponíveis em pt_PT, en e es.
LANGUAGE_STRINGS = {
	"pt_PT": {
		"button": "botão",
		"link": "ligação",
		"state_collapsed": "recolhido",
		"state_expanded": "expandido",
		"state_partially": "parcialmente expandido",
		"state_leaf": "não expansível",
		"state_unknown": "estado desconhecido",
		"reasoning": "Raciocínio",
		"reasoning_en": "Reasoning",
		"reasoning_es": "Razonamiento",
		"one_second": "1 segundo",
		"seconds": "{count} segundos",
		"session_focused": "Sessão focada: {title}.",
		"button_announcement": "{name}, {role}, {state}",
		"button_unsupported": "Este botão não pode ser expandido nem recolhido.",
		"button_toggle_failed": "Não foi possível expandir ou recolher este botão.",
		"current_button": "botão atual",
		"unnamed_button": "botão sem nome",
	},
	"en": {
		"button": "button",
		"link": "link",
		"state_collapsed": "collapsed",
		"state_expanded": "expanded",
		"state_partially": "partially expanded",
		"state_leaf": "not expandable",
		"state_unknown": "unknown state",
		"reasoning": "Reasoning",
		"reasoning_en": "Reasoning",
		"reasoning_es": "Razonamiento",
		"one_second": "1 second",
		"seconds": "{count} seconds",
		"session_focused": "Session focused: {title}.",
		"button_announcement": "{name}, {role}, {state}",
		"button_unsupported": "This button cannot be expanded or collapsed.",
		"button_toggle_failed": "Could not expand or collapse this button.",
		"current_button": "current button",
		"unnamed_button": "unnamed button",
	},
	"es": {
		"button": "botón",
		"link": "enlace",
		"state_collapsed": "contraído",
		"state_expanded": "expandido",
		"state_partially": "parcialmente expandido",
		"state_leaf": "no expandible",
		"state_unknown": "estado desconocido",
		"reasoning": "Razonamiento",
		"reasoning_en": "Reasoning",
		"reasoning_es": "Razonamiento",
		"one_second": "1 segundo",
		"seconds": "{count} segundos",
		"session_focused": "Sesión enfocada: {title}.",
		"button_announcement": "{name}, {role}, {state}",
		"button_unsupported": "Este botón no se puede expandir ni contraer.",
		"button_toggle_failed": "No se pudo expandir ni contraer este botón.",
		"current_button": "botón actual",
		"unnamed_button": "botón sin nombre",
	},
}


_LANGUAGE_HANDLER_MISSING = False


def _ui_language():
	"""Devolve o idioma da interface do NVDA, limitado aos idiomas suportados."""
	global _LANGUAGE_HANDLER_MISSING
	handler = sys.modules.get("languageHandler")
	if handler is None and not _LANGUAGE_HANDLER_MISSING:
		try:
			import languageHandler as handler
		except Exception:
			_LANGUAGE_HANDLER_MISSING = True
			handler = None
	try:
		language = (handler.getLanguage() or "").replace("-", "_").lower() if handler is not None else ""
	except Exception:
		language = ""
	if language.startswith("en"):
		return "en"
	if language.startswith("es"):
		return "es"
	return "pt_PT"


def _t(key, **values):
	"""Traduz uma chave nova/alteração para pt_PT, en ou es."""
	language = _ui_language()
	table = LANGUAGE_STRINGS.get(language) or LANGUAGE_STRINGS["pt_PT"]
	template = table.get(key) or LANGUAGE_STRINGS["pt_PT"].get(key) or key
	try:
		return template.format(**values)
	except Exception:
		return template


def _caret_reason():
	"""Motivo de fala compatível com NVDA moderno e versões antigas."""
	try:
		reason = getattr(controlTypes, "OutputReason", None)
		if reason is not None and hasattr(reason, "CARET"):
			return reason.CARET
	except Exception:
		pass
	return getattr(speech, "REASON_CARET", None)


# ---------------------------------------------------------------------------
# Utilitários de texto
# ---------------------------------------------------------------------------

def clean_for_speech(text):
	"""Converte texto com markdown em texto legível por sintetizador."""
	if not text:
		return ""
	text = str(text).replace("\r\n", "\n").replace("\r", "\n")
	text = re.sub(r"```.*?```", " [bloco de código] ", text, flags=re.S)
	text = re.sub(r"`([^`\n]*)`", r"\1", text)
	text = re.sub(r"\*\*([^*\n]+)\*\*", r"\1", text)
	text = re.sub(r"__([^_\n]+)__", r"\1", text)
	text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.M)
	text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.M)
	text = re.sub(r"^\s*\d+\.\s+", "", text, flags=re.M)
	text = re.sub(r"^\s*>\s?", "", text, flags=re.M)
	text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "[imagem]", text)
	text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
	text = re.sub(r"\n{3,}", "\n\n", text)
	return text.strip()


def speech_blocks(text):
	"""Divide o texto em blocos navegáveis (parágrafos)."""
	clean = clean_for_speech(text)
	if not clean:
		return []
	blocks = []
	for chunk in re.split(r"\n{2,}", clean):
		chunk = " ".join(line.strip() for line in chunk.split("\n") if line.strip())
		if chunk:
			blocks.append(chunk)
	return blocks


def short_text(text, limit=MAX_SPEECH):
	"""Resumo falado de um texto, sem cortar palavras a meio."""
	clean = clean_for_speech(text).replace("\n", " ")
	clean = re.sub(r"\s{2,}", " ", clean).strip()
	if len(clean) <= limit:
		return clean
	cut = clean[:limit]
	space = cut.rfind(" ")
	if space > limit // 2:
		cut = cut[:space]
	return cut.rstrip(" ,.;:—") + " …"


def format_time(ms):
	"""Formata um timestamp em milissegundos."""
	if not ms:
		return ""
	try:
		return time.strftime("%d-%m-%Y %H:%M", time.localtime(ms / 1000.0))
	except Exception:
		return ""


def format_tokens(count):
	"""Formata um número de tokens de forma legível."""
	try:
		value = int(count or 0)
	except Exception:
		return "0"
	if value >= 1000000:
		return "%.1f milhões" % (value / 1000000.0)
	if value >= 1000:
		return "%.1f mil" % (value / 1000.0)
	return str(value)


def format_cost(value):
	try:
		return "%.4f" % float(value or 0)
	except Exception:
		return "0"


# ---------------------------------------------------------------------------
# Resumo de ferramentas
# ---------------------------------------------------------------------------

TOOL_LABELS = {
	"read": ("leu o ficheiro", "path"),
	"write": ("criou o ficheiro", "path"),
	"edit": ("editou o ficheiro", "path"),
	"patch": ("alterou o ficheiro", "path"),
	"multiedit": ("editou o ficheiro", "path"),
	"execute": ("executou um comando", "command"),
	"execute_code": ("executou um comando", "command"),
	"bash": ("executou um comando", "command"),
	"shell": ("executou um comando", "command"),
	"grep": ("pesquisou texto", "pattern"),
	"glob": ("procurou ficheiros", "pattern"),
	"ls": ("listou ficheiros", "path"),
	"list": ("listou ficheiros", "path"),
	"webfetch": ("consultou a web", "url"),
	"websearch": ("pesquisou na web", "query"),
	"task": ("iniciou uma subtarefa", "description"),
	"todowrite": ("atualizou as tarefas", None),
	"question": ("colocou uma pergunta", "question"),
}

def tool_label(name):
	"""Devolve o verbo em português para uma ferramenta do OpenCode."""
	key = (name or "").strip().lower()
	return TOOL_LABELS.get(key, ("usou a ferramenta %s" % (name or "desconhecida"), None))[0]


def tool_input_summary(part):
	"""Resumo do argumento principal de uma chamada de ferramenta."""
	name = (part.get("name") or "").strip().lower()
	state = part.get("state") or {}
	data = state.get("input") or state.get("arguments") or {}
	if not isinstance(data, dict):
		return short_text(str(data), 120)
	entry = TOOL_LABELS.get(name)
	key = entry[1] if entry else None
	value = None
	if key and data.get(key):
		value = data.get(key)
	else:
		for candidate in ("command", "path", "pattern", "query", "url", "description", "prompt", "content"):
			if data.get(candidate):
				value = data.get(candidate)
				break
	if not value:
		return ""
	text = short_text(str(value), MAX_TOOL_INPUT)
	return text


def tool_output_text(part):
	"""Extrai o resultado de uma ferramenta."""
	state = part.get("state") or {}
	for key in ("output", "content", "result", "text", "stdout"):
		value = state.get(key)
		if isinstance(value, str) and value.strip():
			return value
		if isinstance(value, list):
			pieces = []
			for item in value:
				if isinstance(item, dict):
					piece = item.get("text") or item.get("content") or ""
					if isinstance(piece, str):
						pieces.append(piece)
				elif isinstance(item, str):
					pieces.append(item)
			joined = "\n".join(p for p in pieces if p.strip())
			if joined.strip():
				return joined
	for key in ("error", "message"):
		value = state.get(key)
		if isinstance(value, str) and value.strip():
			return value
		if isinstance(value, dict) and value.get("message"):
			return str(value.get("message"))
	return ""


def tool_error_text(part):
	"""Mensagem de erro de uma ferramenta, se existir."""
	state = part.get("state") or {}
	status = str(state.get("status") or "").lower()
	if status not in ("error", "failed"):
		return ""
	for key in ("error", "message"):
		value = state.get(key)
		if isinstance(value, str) and value.strip():
			return value
		if isinstance(value, dict):
			return str(value.get("message") or value)
	return ""


# ---------------------------------------------------------------------------
# Construção da cronologia virtual
# ---------------------------------------------------------------------------

def build_items(messages):
	"""Converte as mensagens da API numa lista plana de itens navegáveis.

	Cada item é um dicionário com:
	  kind    - pergunta | resposta | raciocinio | ferramenta | erro
	  label   - nomes falados ("Resposta", "Raciocínio", "Ferramenta: …")
	  text    - texto curto para anúncio imediato
	  detail  - texto completo para leitura pausada
	  key     - identificador estável para manter a posição entre atualizações
	"""
	items = []
	ordered = sorted(messages, key=lambda m: m.get("time", {}).get("created") or 0)
	for message in ordered:
		message_type = message.get("type") or message.get("role") or ""
		message_id = message.get("id") or "msg"
		if message_type == "user":
			text = message.get("text") or ""
			if not text and isinstance(message.get("content"), list):
				text = "\n".join(
					part.get("text", "") for part in message["content"]
					if isinstance(part, dict) and part.get("type") == "text"
				)
			if not text.strip():
				continue
			items.append({
				"kind": "pergunta",
				"label": "A tua mensagem",
				"text": short_text(text),
				"detail": clean_for_speech(text),
				"key": "user:%s" % message_id,
			})
		elif message_type == "assistant":
			for index, part in enumerate(message.get("content") or []):
				if not isinstance(part, dict):
					continue
				part_type = part.get("type")
				if part_type == "text":
					text = part.get("text") or ""
					blocks = speech_blocks(text)
					if not blocks:
						continue
					for block_index, block in enumerate(blocks):
						items.append({
							"kind": "resposta",
							"label": "Resposta do assistente",
							"text": short_text(block),
							"detail": block,
							"key": "assistant:%s:%d:%d" % (message_id, index, block_index),
						})
				elif part_type == "reasoning":
					text = part.get("text") or ""
					detail = clean_for_speech(text)
					if not detail:
						continue
					items.append({
						"kind": "raciocinio",
						"label": "Raciocínio",
						"text": short_text(detail),
						"detail": detail,
						"key": "reasoning:%s:%d" % (message_id, index),
					})
				elif part_type == "step-start" or part_type == "step-finish":
					continue
				elif part_type == "tool":
					status = str((part.get("state") or {}).get("status") or "").lower()
					label = "Ferramenta: %s" % tool_label(part.get("name"))
					if status == "running":
						label += ", a executar"
					elif status == "error":
						label += ", com erro"
					summary = tool_input_summary(part)
					output = tool_output_text(part)
					detail_parts = []
					if summary:
						detail_parts.append(summary)
					if output:
						# Guardar o resultado integral: a leitura completa é feita por Enter.
						detail_parts.append(clean_for_speech(output))
					error = tool_error_text(part)
					if error:
						detail_parts.append("Erro: %s" % clean_for_speech(error))
					text = summary or (short_text(output, 120) if output else tool_label(part.get("name")))
					items.append({
						"kind": "ferramenta",
						"label": label,
						"text": text,
						"detail": "\n".join(detail_parts),
						"key": "tool:%s:%s" % (message_id, part.get("id") or index),
						"running": status == "running",
					})
			error = message.get("error") or {}
			if message.get("finish") == "error" or error:
				error_type = str(error.get("type") or "").lower() if isinstance(error, dict) else ""
				error_text = (error.get("message") or error.get("type") or "") if isinstance(error, dict) else str(error or "")
				if error_type == "aborted":
					items.append({
						"kind": "nota",
						"label": "Turno interrompido pelo utilizador",
						"text": "",
						"detail": "",
						"key": "aborted:%s" % message_id,
					})
				elif error_text or message.get("finish") == "error":
					detail = clean_for_speech(error_text) or error_type or "erro"
					items.append({
						"kind": "erro",
						"label": "Erro",
						"text": short_text(detail),
						"detail": detail,
						"key": "assistant-error:%s" % message_id,
					})
		elif message_type == "compaction":
			summary = message.get("summary") or message.get("text") or ""
			detail = clean_for_speech(summary)
			items.append({
				"kind": "nota",
				"label": "Conversa compactada",
				"text": short_text(detail) or "Conversa compactada",
				"detail": detail,
				"key": "compaction:%s" % message_id,
			})
		elif message_type == "model-switched":
			model = message.get("model") or {}
			previous = message.get("previous") or {}
			items.append({
				"kind": "nota",
				"label": "Modelo alterado",
				"text": "%s do %s (antes %s)" % (
					model.get("id") or "desconhecido",
					model.get("providerID") or "desconhecido",
					previous.get("id") or "desconhecido",
				),
				"detail": clean_for_speech(message.get("text") or ""),
				"key": "model:%s" % message_id,
			})
		elif message_type == "idle" or message.get("outcome"):
			outcome = message.get("outcome")
			error = message.get("error") or {}
			if isinstance(error, dict):
				error_text = error.get("message") or error.get("type") or ""
			else:
				error_text = str(error or "")
			if outcome == "interrupted":
				if not (items and items[-1]["kind"] == "nota"
						and items[-1]["label"] == "Turno interrompido pelo utilizador"):
					items.append({
						"kind": "nota",
						"label": "Turno interrompido pelo utilizador",
						"text": "",
						"detail": "",
						"key": "interrupted:%s" % message_id,
					})
			elif outcome and outcome not in ("completed", "succeeded", "success", "ok", None):
				translations = {
					"failed": "Turno falhou",
					"error": "Turno com erro",
					"aborted": "Turno abortado",
					"interrupted": "Turno interrompido",
				}
				label = translations.get(outcome, "Turno terminado: %s" % outcome)
				if error_text and items and items[-1]["kind"] == "erro" and error_text in items[-1].get("detail", ""):
					continue
				items.append({
					"kind": "erro",
					"label": label,
					"text": short_text(error_text) or outcome,
					"detail": clean_for_speech(error_text) or outcome,
					"key": "outcome:%s" % message_id,
				})
			elif error_text:
				if items and items[-1]["kind"] == "erro" and error_text in items[-1].get("detail", ""):
					continue
				items.append({
					"kind": "erro",
					"label": "Erro",
					"text": short_text(error_text),
					"detail": clean_for_speech(error_text),
					"key": "error:%s" % message_id,
				})
	return items


def fingerprint(messages):
	"""Assinatura completa: deteta alterações em qualquer mensagem ou parte."""
	try:
		payload = json.dumps(
			messages, ensure_ascii=False, sort_keys=True,
			separators=(",", ":"), default=str,
		).encode("utf-8")
		return hashlib.sha256(payload).hexdigest()
	except Exception:
		return repr(messages)


# ---------------------------------------------------------------------------
# Cliente da API local
# ---------------------------------------------------------------------------

class OpenCodeAPI:
	"""Descobre e utiliza o servidor local do OpenCode Desktop."""

	def __init__(self):
		self.base = None
		self.password = None
		self.version = None
		self.service_mtime = None
		self.last_error = None
		self._last_attempt = 0.0

	# -- descoberta ---------------------------------------------------------

	def _home(self):
		try:
			return os.path.expanduser("~")
		except Exception:
			return os.environ.get("USERPROFILE", "")

	def _service_paths(self):
		home = self._home()
		if not home:
			return []
		return [
			os.path.join(home, STATE_DIRNAME, SERVICE_FILE),
			os.path.join(home, CONFIG_DIRNAME, SERVICE_FILE),
		]

	def _read_service_files(self):
		"""Lê os ficheiros service.json conhecidos."""
		result = {}
		for path in self._service_paths():
			try:
				if not os.path.isfile(path):
					continue
				mtime = os.path.getmtime(path)
				with open(path, "r", encoding="utf-8") as stream:
					data = json.load(stream)
				if not isinstance(data, dict):
					continue
				entry = result.setdefault("files", {})
				entry[path] = (mtime, data)
				if data.get("url") and "url" not in result:
					result["url"] = data["url"]
				if data.get("password") and "password" not in result:
					result["password"] = data["password"]
				if data.get("version") and "version" not in result:
					result["version"] = data["version"]
				if data.get("pid") and "pid" not in result:
					result["pid"] = data["pid"]
			except Exception:
				continue
		return result

	def _try_port_scan(self):
		"""Procura a porta do servidor nos processos do OpenCode."""
		try:
			import psutil
		except Exception:
			return None
		config = self._read_service_files().get("password")
		if not config:
			return None
		candidates = []
		try:
			for process in psutil.process_iter(["name"]):
				name = (process.info.get("name") or "").lower()
				if not name.startswith("opencode"):
					continue
				try:
					for connection in process.net_connections(kind="inet"):
						if connection.status == "LISTEN" and connection.laddr:
							port = connection.laddr[1]
							if port and port not in candidates:
								candidates.append(port)
				except Exception:
					continue
		except Exception:
			return None
		for port in candidates:
			base = "http://127.0.0.1:%d" % port
			if self._probe(base, config):
				return base
		return None

	@staticmethod
	def _is_loopback_url(base, allow_query=False):
		"""Aceita apenas URLs HTTP cujo destino é inequivocamente local."""
		try:
			parsed = urllib.parse.urlsplit(str(base))
			if parsed.scheme.lower() != "http":
				return False
			if parsed.username is not None or parsed.password is not None:
				return False
			if (parsed.query and not allow_query) or parsed.fragment:
				return False
			port = parsed.port
			if port is not None and not (1 <= port <= 65535):
				return False
			host = (parsed.hostname or "").lower()
			if not host:
				return False
			if host == "localhost":
				return True
			return ipaddress.ip_address(host).is_loopback
		except (TypeError, ValueError, UnicodeError):
			return False

	def _probe(self, base, password):
		if not self._is_loopback_url(base):
			return False
		try:
			response = self._raw(base, password, "/api/session/active", timeout=3)
			return response is not None
		except Exception:
			return False

	def _raw(self, base, password, path, payload=None, timeout=FETCH_TIMEOUT):
		"""Executa um pedido apenas para loopback, sem proxies nem redirecionamentos."""
		import urllib.error
		import urllib.request
		if not self._is_loopback_url(base):
			return None
		url = base.rstrip("/") + path
		if not self._is_loopback_url(url, allow_query=True):
			return None
		request = urllib.request.Request(url, method="GET" if payload is None else "POST")
		request.add_header("Authorization", self._auth_header(password))
		request.add_header("Accept", "application/json")
		if payload is not None:
			request.add_header("Content-Type", "application/json")
			request.data = json.dumps(payload).encode("utf-8")
		class _NoRedirect(urllib.request.HTTPRedirectHandler):
			def redirect_request(self, req, fp, code, msg, headers, new_url):
				return None
		try:
			opener = urllib.request.build_opener(
				urllib.request.ProxyHandler({}), _NoRedirect()
			)
			with opener.open(request, timeout=timeout) as response:
				return response.read().decode("utf-8", "replace")
		except urllib.error.HTTPError:
			return None
		except Exception:
			return None

	def _auth_header(self, password):
		return "Basic " + base64.b64encode(
			("opencode:%s" % password).encode("utf-8")
		).decode("ascii")

	def discover(self, force=False):
		"""Localiza o servidor. Devolve True em caso de sucesso."""
		now = time.monotonic()
		if not force and self.base and (now - self._last_attempt) < 5:
			return True
		self._last_attempt = now
		data = self._read_service_files()
		url = data.get("url")
		password = data.get("password")
		mtime = None
		files = data.get("files") or {}
		if files:
			mtime = max(item[0] for item in files.values())
		changed = mtime != self.service_mtime
		if url and password:
			if self._probe(url, password):
				self.base = url
				self.password = password
				self.version = data.get("version") or self.version
				self.service_mtime = mtime
				self.last_error = None
				return True
		# O ficheiro pode estar desatualizado: tentar a porta dos processos.
		base = self._try_port_scan()
		if base:
			self.base = base
			self.password = data.get("password")
			self.service_mtime = mtime
			self.last_error = None
			return True
		if changed or not self.last_error:
			self.last_error = "servidor não encontrado"
		self.base = None
		self.password = None
		return False

	def request(self, path, payload=None, retry=True):
		"""Pedido autenticado. Devolve o objeto JSON ou None."""
		if not self.discover():
			return None
		text = self._raw(self.base, self.password, path, payload)
		if text is None and retry:
			# A password pode ter sido renovada pelo OpenCode.
			self.discover(force=True)
			text = self._raw(self.base, self.password, path, payload)
		if not text:
			return None
		try:
			return json.loads(text)
		except Exception:
			return None

	def post(self, path, payload):
		return self.request(path, payload=payload)

	# -- endpoints ----------------------------------------------------------

	def sessions(self, limit=SESSIONS_LIMIT):
		"""Devolve todas as sessões, seguindo o cursor da API OpenCode."""
		import urllib.parse
		collected = []
		seen = set()
		cursor = None
		for _page in range(50):
			query = {"order": "desc", "limit": str(min(max(int(limit), 1), 200))}
			if cursor:
				query["cursor"] = cursor
			data = self.request("/api/session?%s" % urllib.parse.urlencode(query))
			if not isinstance(data, dict):
				break
			rows = data.get("data")
			if not isinstance(rows, list):
				break
			fresh = [row for row in rows if isinstance(row, dict) and row.get("id") not in seen]
			for row in fresh:
				seen.add(row.get("id"))
			collected.extend(fresh)
			cursor = (data.get("cursor") or {}).get("next")
			if not cursor or not fresh:
				break
		return collected

	def session(self, session_id):
		data = self.request("/api/session/%s" % session_id)
		if not isinstance(data, dict):
			return None
		return data.get("data") or data.get("session")

	def messages(self, session_id):
		"""Lê as mensagens da sessão, paginando com o cursor quando preciso.

		O servidor devolve no máximo 200 mensagens por pedido e trunca as mais
		antigas sem aviso; por isso pede-se sempre o limite máximo. A API atual
		expõe ``cursor.next`` para continuar a partir das mensagens mais
		recentes; versões antigas usavam apenas ``cursor.previous``, que é
		seguido como alternativa de compatibilidade.
		"""
		import urllib.parse
		collected = []
		seen = set()
		cursor = None
		for _page in range(MAX_MESSAGE_PAGES):
			query = {"limit": str(MESSAGES_PER_PAGE)}
			if cursor:
				query["cursor"] = cursor
			path = "/api/session/%s/message?%s" % (session_id, urllib.parse.urlencode(query))
			data = self.request(path)
			if not isinstance(data, dict):
				break
			rows = data.get("data")
			if not isinstance(rows, list):
				break
			fresh = [row for row in rows if row.get("id") not in seen]
			for row in fresh:
				seen.add(row.get("id"))
			collected.extend(fresh)
			cursor_info = data.get("cursor") or {}
			if "next" in cursor_info:
				cursor = cursor_info.get("next")
			else:
				cursor = cursor_info.get("previous")
			if not cursor or not fresh:
				break
		return collected

	def active(self):
		data = self.request("/api/session/active")
		if not isinstance(data, dict):
			return {}
		rows = data.get("data")
		return rows if isinstance(rows, dict) else {}

	def permissions(self, session_id):
		data = self.request("/api/session/%s/permission" % session_id)
		if not isinstance(data, dict):
			return []
		rows = data.get("data")
		return rows if isinstance(rows, list) else []

	def send_prompt(self, session_id, text):
		return self.post("/api/session/%s/prompt" % session_id, {"text": text})


# ---------------------------------------------------------------------------
# Diálogo de escrita de mensagem
# ---------------------------------------------------------------------------

def _prompt_dialog(parent, session_title):
	"""Mostra um diálogo multi-linha e devolve o texto escrito (ou None)."""
	import wx

	class PromptDialog(wx.Dialog):
		def __init__(self):
			super(PromptDialog, self).__init__(
				parent,
				title="Escrever mensagem para o OpenCode",
				size=wx.Size(700, 420),
			)
			panel = wx.Panel(self)
			box = wx.BoxSizer(wx.VERTICAL)
			info = wx.StaticText(
				panel,
				label="Sessão: %s\nEscreve a mensagem e prime Enviar. O separador dá linha nova." % session_title,
			)
			box.Add(info, flag=wx.ALL, border=10)
			self.text = wx.TextCtrl(panel, style=wx.TE_MULTILINE)
			self.text.SetFocus()
			box.Add(self.text, proportion=1, flag=wx.EXPAND | wx.LEFT | wx.RIGHT, border=10)
			buttons = wx.BoxSizer(wx.HORIZONTAL)
			send = wx.Button(self, wx.ID_OK, label="&Enviar")
			cancel = wx.Button(self, wx.ID_CANCEL, label="&Cancelar")
			send.SetDefault()
			buttons.Add(send, flag=wx.ALL, border=5)
			buttons.Add(cancel, flag=wx.ALL, border=5)
			box.Add(buttons, flag=wx.ALIGN_CENTER | wx.ALL, border=10)
			panel.SetSizer(box)

	dialog = PromptDialog()
	try:
		if dialog.ShowModal() == wx.ID_OK:
			text = dialog.text.GetValue()
			return text if text.strip() else None
		return None
	finally:
		dialog.Destroy()


def _choice_dialog(parent, title, prompt, rows):
	"""Diálogo de lista para escolher uma sessão. Devolve o valor escolhido."""
	import wx

	class ListDialog(wx.Dialog):
		def __init__(self):
			super(ListDialog, self).__init__(
				parent,
				title=title,
				size=wx.Size(640, 420),
			)
			panel = wx.Panel(self)
			box = wx.BoxSizer(wx.VERTICAL)
			box.Add(wx.StaticText(panel, label=prompt), flag=wx.ALL, border=10)
			self.list = wx.ListBox(panel, choices=[str(label) for label, _ in rows], style=wx.LB_SINGLE)
			if rows:
				self.list.SetSelection(0)
			box.Add(self.list, proportion=1, flag=wx.EXPAND | wx.LEFT | wx.RIGHT, border=10)
			buttons = wx.BoxSizer(wx.HORIZONTAL)
			open_button = wx.Button(panel, wx.ID_OK, label="&Abrir")
			cancel_button = wx.Button(panel, wx.ID_CANCEL, label="&Cancelar")
			open_button.SetDefault()
			buttons.Add(open_button, flag=wx.ALL, border=5)
			buttons.Add(cancel_button, flag=wx.ALL, border=5)
			box.Add(buttons, flag=wx.ALIGN_CENTER | wx.ALL, border=10)
			panel.SetSizer(box)
			self.list.Bind(wx.EVT_LISTBOX_DCLICK, self.on_activate)
			self.list.SetFocus()

		def on_activate(self, event):
			if self.list.GetSelection() >= 0:
				self.EndModal(wx.ID_OK)

	dialog = ListDialog()
	try:
		if dialog.ShowModal() == wx.ID_OK:
			index = dialog.list.GetSelection()
			if index < 0:
				return None
			return rows[index][1]
		return None
	finally:
		dialog.Destroy()


# ---------------------------------------------------------------------------
# Módulo da aplicação
# ---------------------------------------------------------------------------

class AppModule(appModuleHandler.AppModule):
	"""Comandos de acessibilidade para o OpenCode Desktop (Rune 2.x).

	A navegação usa primeiro a cronologia UIA (TextInfo linha a linha e, se
	não houver texto, o instantâneo dos grupos visíveis). A API local do
	OpenCode serve de cronologia virtual de recurso e fornece os extras.
	"""

	# O NVDA acrescenta automaticamente o prefixo «script_» aos valores.
	__gestures = {
		"kb:alt+1": "timelineStart",
		"kb:alt+2": "timelineEnd",
		"kb:alt+3": "focusPrompt",
		"kb:alt+4": "sendPrompt",
		"kb:alt+5": "reportStatus",
		"kb:alt+6": "sessionList",
		"kb:alt+c": "copyItem",
		"kb:downArrow": "timelineNext",
		"kb:upArrow": "timelinePrevious",
		"kb:space": "timelineSpace",
		"kb:home": "firstItem",
		"kb:end": "lastItem",
		"kb:enter": "readFull",
		"kb:escape": "exitTimeline",
		"kb:NVDA+control+f12": "diagnoseTimeline",
	}

	MAX_SEARCH_NODES = 3000
	MAX_TIMELINE_NODES = 900
	MAX_CHILDREN_PER_NODE = 100
	SCROLL_SETTLE_MS = 200

	# Limites da descoberta de botões intercalados (uma vez por entrada ou
	# expansão; nunca uma pesquisa integral da árvore a cada tecla).
	INLINE_MAX_GROUPS = 60
	INLINE_MAX_NODES = 450
	INLINE_MAX_NODES_PER_GROUP = 60
	INLINE_MAX_DEPTH = 8
	INLINE_MAX_CHILDREN = 24

	def __init__(self, *args, **kwargs):
		super(AppModule, self).__init__(*args, **kwargs)
		self.api = OpenCodeAPI()
		self._init_state()

	def _init_state(self):
		"""Inicializa o estado usado pela navegação UIA e pela API."""
		self._navigationActive = False
		self._api_active = False
		self._api_fallback_reason = ""

		# Estado UIA (TextInfo + instantâneo dos grupos visíveis).
		self._timeline = None
		self._scrollContainer = None
		self._items = []
		self._historyGroups = []
		self._index = None
		self._selectedKey = None
		self._metadata = {}
		self._pendingStart = None
		self._scrollPending = False
		self._generation = 0
		self._refreshPending = False
		self._boundaryRefreshNotBefore = 0.0
		self._textCursor = None
		self._textTimeline = None

		# Botões intercalados na cronologia (TextInfo + geometria UIA).
		self._inlineCurrent = None
		self._inlinePrevCursor = None
		self._inlineButtons = []
		self._inlineCacheTimeline = None
		self._inlineCacheValid = False
		self._inlineScans = 0
		self._inlineBoundaryScanKey = None
		self._inlineBoundaryScanAt = 0.0

		# Accessible navigation state for interactive OpenCode questions.
		self._questionKey = None
		self._questionIndex = 0

		# Estado da API (cronologia virtual de recurso e extras).
		self._session_id = None
		self._session_title = ""
		self._sessions_loading = False
		self._session_switcher_active = False
		self._session_switcher_results = []
		self._session_switcher_index = -1
		self._api_items = []
		self._api_index = 0
		self._api_fingerprint = None
		self._last_updated = None
		self._poll_handle = None
		self._last_busy = None
		self._pending_new = 0
		self._timeline_loading = False
		self._timeline_load_generation = 0
		self._poll_in_flight = False

	# -- infraestrutura -----------------------------------------------------

	def _role(self, name):
		return getattr(controlTypes.Role, name, None)

	def _app_is_foreground(self):
		try:
			obj = api.getForegroundObject()
			if obj is None:
				return False
			app_module = getattr(obj, "appModule", None)
			if app_module is None:
				return False
			name = (getattr(app_module, "appName", "") or "").lower()
			return "opencode" in name
		except Exception:
			return False

	def _find_by_automation_id(self, prefix, root=None):
		"""Procura um elemento UIA pelo prefixo do AutomationId."""
		if root is None:
			try:
				root = api.getForegroundObject()
			except Exception:
				root = None
			if root is None:
				try:
					root = api.getFocusObject()
				except Exception:
					return None
		queue = [root]
		seen = set()
		while queue and len(seen) < 1500:
			obj = queue.pop(0)
			if obj is None or id(obj) in seen:
				continue
			seen.add(id(obj))
			try:
				automation_id = getattr(obj, "UIAAutomationId", None) or ""
				if isinstance(automation_id, str) and automation_id.startswith(prefix):
					return obj
			except Exception:
				pass
			try:
				queue.extend(obj.children)
			except Exception:
				pass
		return None

	def _session_from_uia(self):
		"""Identifica a sessão visível na janela do OpenCode."""
		obj = self._find_by_automation_id("session-body-")
		if obj is None:
			obj = self._find_by_automation_id("session-header-")
		if obj is None:
			obj = self._find_by_automation_id("t-ses_")
		if obj is None:
			return None
		try:
			automation_id = getattr(obj, "UIAAutomationId", "") or ""
		except Exception:
			return None
		for prefix in ("session-body-", "session-header-", "t-ses_"):
			if automation_id.startswith(prefix):
				session_id = automation_id[len(prefix):]
				return session_id or None
		return None

	def _resolve_session(self, announce=True):
		"""Resolve a sessão visível na interface, sem escolher abas arbitrárias.

		A cronologia UIA contém apenas a sessão activa. O identificador obtido
		dessa cronologia prevalece; uma escolha da lista só é aceite depois de
		a interface confirmar que a sessão escolhida ficou activa.
		"""
		session_id = self._session_from_uia()
		if session_id:
			self._session_id = session_id
			return session_id
		if self._session_id:
			return self._session_id
		if announce:
			ui.message(
				"Não foi possível identificar a sessão atual. "
				"Usa Alt+6 para escolher explicitamente uma sessão."
			)
		return None

	def _focus_object(self, obj):
		"""Move o foco real do Windows para um objeto UIA."""
		return self._setRealFocus(obj)

	def _select_uia_item(self, obj):
		"""Selecciona um separador/resultado através do padrão UIA correcto."""
		try:
			pattern = obj.UIAElement.GetCurrentPattern(
				UIAHandler.UIA_SelectionItemPatternId
			)
			pattern = pattern.QueryInterface(
				UIAHandler.IUIAutomationSelectionItemPattern
			)
			pattern.Select()
			api.processPendingEvents()
			return True
		except Exception:
			return False

	def _dispatch_to_ui(self, callback, *args):
		"""Agenda uma função no ciclo principal do NVDA a partir de uma thread."""
		try:
			import wx
			wx.CallAfter(callback, *args)
			return
		except Exception:
			pass
		try:
			core.callLater(0, callback, *args)
		except Exception:
			pass

	# -- estado e transições -------------------------------------------------

	def _reset_history(self):
		self._deactivate_api()
		self._resetHistory()

	def _deactivate_api(self, clear=True):
		"""Cancela carregamentos/sondagens da API e sai do modo API."""
		self._timeline_load_generation += 1
		self._timeline_loading = False
		self._stop_polling()
		self._api_active = False
		self._poll_in_flight = False
		if clear:
			self._api_items = []
			self._api_index = 0
			self._api_fingerprint = None
			self._last_busy = None
			self._pending_new = 0

	def _invalidate_inline_cache(self):
		"""Marca a lista de botões como desatualizada sem mexer no cursor."""
		self._inlineButtons = []
		self._inlineCacheTimeline = None
		self._inlineCacheValid = False
		self._inlineBoundaryScanKey = None
		self._inlineBoundaryScanAt = 0.0

	def _clear_inline_state(self, clear_cache=False):
		"""Abandona o cursor lógico em botões intercalados."""
		self._inlineCurrent = None
		self._inlinePrevCursor = None
		if clear_cache:
			self._invalidate_inline_cache()

	def _deactivate_all(self):
		"""Termina a navegação e limpa o estado UIA e API."""
		self._navigationActive = False
		self._deactivate_api()
		self._resetHistory()
		self._clear_inline_state(clear_cache=True)

	def _fallback_to_api(self, go_to_end=False, reason=""):
		"""Usa a cronologia virtual da API quando a árvore UIA não serve."""
		self._api_fallback_reason = reason or ""
		self._clear_inline_state(clear_cache=True)
		self._resetHistory()
		self._api_active = False
		self._navigationActive = True
		self._begin_timeline_load(go_to_end)

	# -- UIA: localização e instantâneo -------------------------------------

	def _parent(self, obj):
		try:
			return obj.parent
		except Exception:
			return None

	def _children(self, obj):
		# A NVDA expõe os filhos da vista de controlo UIA como lista. Preferir
		# essa lista completa; manter firstChild/next como compatibilidade.
		try:
			children = getattr(obj, "children", None)
			if children is not None:
				return list(children)[:self.MAX_CHILDREN_PER_NODE]
		except Exception:
			pass
		result = []
		try:
			child = obj.firstChild
			count = 0
			while child is not None and count < self.MAX_CHILDREN_PER_NODE:
				result.append(child)
				child = child.next
				count += 1
		except Exception:
			pass
		return result

	def _ancestorWithId(self, obj, automation_id):
		seen = set()
		while obj is not None and id(obj) not in seen:
			seen.add(id(obj))
			try:
				if getattr(obj, "UIAAutomationId", None) == automation_id:
					return obj
			except Exception:
				pass
			obj = self._parent(obj)
		return None

	def _questionContext(self, focus=None):
		"""Return the active question and its options when focus is inside it."""
		if focus is None:
			try:
				focus = api.getFocusObject()
			except Exception:
				return None
		try:
			if focus.role == self._role("EDITABLETEXT"):
				return None
			if (getattr(focus, "UIAAutomationId", "") or "") == "q-input":
				return None
		except Exception:
			pass
		question = self._ancestorWithId(focus, "question")
		if question is None:
			return None
		options = self._find_by_automation_id("q-options-", root=question)
		if options is None:
			return None
		return question, options

	def _questionEntries(self, options):
		"""Read the option names and their descriptions."""
		entries = []
		for obj in self._children(options):
			try:
				if obj.role != self._role("LISTITEM"):
					continue
			except Exception:
				continue
			try:
				name = (getattr(obj, "name", None) or "").strip()
			except Exception:
				name = ""
			description = ""
			try:
				desc_obj = self._find_by_automation_id("description", root=obj)
				if desc_obj is not None:
					description = (getattr(desc_obj, "name", None) or "").strip()
			except Exception:
				pass
			if name:
				entries.append({"obj": obj, "name": name, "description": description})
		return entries

	def _questionMove(self, direction):
		"""Move through options and announce each option without selecting it."""
		context = self._questionContext()
		if context is None:
			return False
		question, options = context
		entries = self._questionEntries(options)
		if not entries:
			return False
		prompt = self._find_by_automation_id("q-text", root=question)
		try:
			prompt_text = (getattr(prompt, "name", None) or "").strip()
		except Exception:
			prompt_text = ""
		try:
			list_id = getattr(options, "UIAAutomationId", "") or ""
		except Exception:
			list_id = ""
		key = (list_id, prompt_text, len(entries))
		if key != self._questionKey:
			self._questionKey = key
			self._questionIndex = 0 if direction >= 0 else len(entries) - 1
		else:
			self._questionIndex = max(0, min(len(entries) - 1, self._questionIndex + direction))
		entry = entries[self._questionIndex]
		message = "Opção %d de %d: %s" % (self._questionIndex + 1, len(entries), entry["name"])
		if entry["description"]:
			message += ". " + entry["description"]
		ui.message(message)
		return True

	def _questionSelect(self):
		"""Select the currently announced option through UIA SelectionItem."""
		context = self._questionContext()
		if context is None:
			return False
		_, options = context
		entries = self._questionEntries(options)
		if not entries:
			return False
		if self._questionKey is None or self._questionIndex >= len(entries):
			self._questionIndex = 0
		entry = entries[self._questionIndex]
		try:
			pattern = entry["obj"].UIAElement.GetCurrentPattern(UIAHandler.UIA_SelectionItemPatternId)
			pattern = pattern.QueryInterface(UIAHandler.IUIAutomationSelectionItemPattern)
			pattern.Select()
			api.processPendingEvents()
			ui.message("Selecionada: %s" % entry["name"])
			return True
		except Exception:
			ui.message("Não foi possível selecionar a opção %s." % entry["name"])
			return True

	def _isPromptContext(self, obj):
		"""Never take arrow keys away from an edit field or its popup."""
		seen = set()
		while obj is not None and id(obj) not in seen:
			seen.add(id(obj))
			try:
				aid = getattr(obj, "UIAAutomationId", "") or ""
				if aid == "prompt" or aid.startswith("prompt-"):
					return True
				if obj.role == self._role("EDITABLETEXT"):
					return True
			except Exception:
				pass
			obj = self._parent(obj)
		return False

	def _isTimelineContext(self, obj):
		"""Verifica se o objeto pertence à cronologia ou ao seu contentor."""
		if obj is None:
			return False
		scroll = getattr(self, "_scrollContainer", None)
		current = obj
		seen = set()
		while current is not None and id(current) not in seen:
			seen.add(id(current))
			try:
				aid = getattr(current, "UIAAutomationId", "") or ""
				if aid == "prompt" or aid.startswith("prompt-"):
					return False
				if current.role == self._role("EDITABLETEXT"):
					return False
				if aid == "timeline" or current is scroll:
					return True
			except Exception:
				pass
			current = self._parent(current)
		return False

	def _shouldHandleTimelineKeys(self, focus):
		"""As setas só pertencem à cronologia durante o modo explícito."""
		return self._navigationActive and self._isTimelineContext(focus)

	def _getMetadata(self, obj):
		key = id(obj)
		cached = self._metadata.get(key)
		if cached is not None:
			return cached
		try:
			name = (getattr(obj, "name", None) or "").strip()
		except Exception:
			name = ""
		try:
			value = (getattr(obj, "value", None) or "").strip()
		except Exception:
			value = ""
		try:
			role = obj.role
		except Exception:
			role = None
		try:
			aid = getattr(obj, "UIAAutomationId", "") or ""
		except Exception:
			aid = ""
		try:
			states = getattr(obj, "states", set()) or set()
			focusable = bool(getattr(obj, "isFocusable", False)) or (
				controlTypes.State.FOCUSABLE in states
			)
		except Exception:
			focusable = False
		data = (name, value, role, aid, focusable)
		self._metadata[key] = data
		return data

	def _boundedFind(self, automation_id, root=None):
		# Preferir uma subárvore relevante (por exemplo a sessão ativa) a
		# rootNVDAObject, que pode expor uma árvore truncada.
		if root is None:
			try:
				root = self.rootNVDAObject
			except Exception:
				root = None
		if root is None:
			return None
		queue = [root]
		seen = set()
		cursor = 0
		while cursor < len(queue) and len(seen) < self.MAX_SEARCH_NODES:
			obj = queue[cursor]
			cursor += 1
			marker = id(obj)
			if marker in seen:
				continue
			seen.add(marker)
			try:
				if getattr(obj, "UIAAutomationId", None) == automation_id:
					return obj
			except Exception:
				pass
			queue.extend(self._children(obj))
		return None

	def _latestCopyButton(self):
		"""Encontra o botão «Copiar resposta» no último rodapé de resposta."""
		timeline = self._locateTimeline()
		if timeline is None:
			return None
		stack = list(reversed(self._children(timeline)))
		seen = set()
		match = None
		while stack and len(seen) < self.MAX_TIMELINE_NODES:
			obj = stack.pop()
			if id(obj) in seen:
				continue
			seen.add(id(obj))
			try:
				aid = getattr(obj, "UIAAutomationId", "") or ""
				if aid == "copy" and obj.role == self._role("BUTTON"):
					footer = self._ancestorWithId(obj, "reply-footer")
					tail = obj
					has_tail = False
					while tail is not None:
						try:
							parent_id = getattr(tail, "UIAAutomationId", "") or ""
							if parent_id.startswith("tail-msg_"):
								has_tail = True
								break
						except Exception:
							pass
						tail = self._parent(tail)
					if footer is not None and has_tail:
						match = obj
			except Exception:
				pass
			stack.extend(reversed(self._children(obj)))
		return match

	def _locateTimeline(self):
		focus = api.getFocusObject()
		navigator = api.getNavigatorObject()

		# Quando Alt+1 é premido no campo de escrita, timeline não é ancestral
		# do foco. Procurar primeiro na sessão ativa.
		for candidate in (focus, navigator):
			found = self._ancestorWithId(candidate, "timeline")
			if found is not None:
				self._timeline = found
				return found

		session = self._ancestorWithId(focus, "session")
		if session is None:
			session = self._ancestorWithId(navigator, "session")
		if session is not None:
			current = self._boundedFind("timeline", session)
			if current is not None:
				self._timeline = current
				return current

		# O foco pode estar no campo de escrita (prompt), que é irmão da
		# cronologia. Nesse caso, rootNVDAObject pode representar apenas a
		# subárvore do controlo focado. Procurar primeiro na janela ativa
		# completa, independentemente do foco atual.
		try:
			foreground = api.getForegroundObject()
		except Exception:
			foreground = None
		if foreground is not None:
			current = self._boundedFind("timeline", foreground)
			if current is not None:
				self._timeline = current
				return current

		# Último recurso: raiz NVDA do AppModule.
		current = self._boundedFind("timeline")
		if current is not None:
			self._timeline = current
			return current

		# Nunca reutilizar uma cronologia antiga de outra sessão/aba.
		self._timeline = None
		return None

	def _locateScrollContainer(self):
		timeline = self._locateTimeline()
		if timeline is None:
			self._scrollContainer = None
			return None
		current = self._parent(timeline)
		seen = set()
		while current is not None and id(current) not in seen:
			seen.add(id(current))
			try:
				aid = getattr(current, "UIAAutomationId", "") or ""
				if aid.startswith("scroll-") and not aid.endswith("-scroll-area"):
					self._scrollContainer = current
					return current
			except Exception:
				pass
			current = self._parent(current)
		return self._scrollContainer

	def _getScrollPattern(self):
		container = self._locateScrollContainer()
		if container is None:
			return None
		try:
			element = container.UIAElement
			pattern = element.GetCurrentPattern(UIAHandler.UIA_ScrollPatternId)
			return pattern.QueryInterface(UIAHandler.IUIAutomationScrollPattern)
		except Exception:
			return None

	def _scrollPercent(self):
		try:
			pattern = self._getScrollPattern()
			if pattern is not None:
				return float(pattern.CurrentVerticalScrollPercent)
		except Exception:
			pass
		return None

	def _isUseful(self, obj):
		try:
			name, value, role, aid, focusable = self._getMetadata(obj)
			if not name and not value:
				return False
			if aid in ("verb", "count", "rail") or aid.startswith("file-actions-"):
				return False
			if name.casefold() in (
				"leu", "executou", "editou", "explorou", "raciocínio",
				"read", "executed", "edited",
			):
				return False
			if role in (self._role("BUTTON"), self._role("LINK")):
				return True
			text_roles = (
				"STATICTEXT", "TEXT", "HEADING", "PARAGRAPH",
				"LISTITEM", "CHECKBOX", "RADIOBUTTON", "MENUITEM",
				"TAB", "TREEVIEWITEM", "TABLECELL", "CELL",
			)
			accepted = {self._role(item) for item in text_roles}
			accepted.discard(None)
			return role in accepted
		except Exception:
			return False

	def _groupKey(self, group):
		try:
			aid = getattr(group, "UIAAutomationId", "") or ""
			if aid:
				return aid
			return "group:%s:%s" % (getattr(group, "name", ""), id(group))
		except Exception:
			return "group:%s" % id(group)

	def _stableKey(self, obj, group, group_key):
		path = []
		current = obj
		seen = set()
		while current is not None and current is not group and id(current) not in seen:
			seen.add(id(current))
			name, value, role, aid, focusable = self._getMetadata(current)
			path.append((aid, str(role), name or value))
			current = self._parent(current)
		path.reverse()
		return (group_key, tuple(path))

	def _collectGroupEntries(self, group, group_key, max_nodes=None):
		result = []
		stack = [group]
		seen = set()
		node_limit = max_nodes or self.MAX_TIMELINE_NODES
		while stack and len(seen) < node_limit:
			obj = stack.pop()
			marker = id(obj)
			if marker in seen:
				continue
			seen.add(marker)
			if self._isUseful(obj):
				name, value, role, aid, focusable = self._getMetadata(obj)
				result.append({
					"key": self._stableKey(obj, group, group_key),
					"obj": obj,
					"text": name or value,
					"role": role,
					"aid": aid,
					"focusable": focusable,
				})
			stack.extend(reversed(self._children(obj)))
		return result

	def _collectSnapshotGroups(self, only_new=False):
		self._metadata = {}
		known_keys = {group["key"] for group in self._historyGroups} if only_new else set()
		timeline = self._locateTimeline()
		if timeline is None:
			return []
		groups = []
		for child in self._children(timeline):
			try:
				aid = getattr(child, "UIAAutomationId", "") or ""
			except Exception:
				aid = ""
			if not (
				aid.startswith("t-msg_")
				or aid.startswith("th-msg_")
				or aid.startswith("c-msg_")
				or aid.startswith("c-ev-msg_")
				or aid.startswith("cmp-msg_")
				or aid.startswith("c-call-")
				or aid.startswith("q-call-")
				or aid.startswith("u-msg_")
				or aid.startswith("tail-msg_")
			):
				continue
			key = self._groupKey(child)
			if key in known_keys:
				continue
			groups.append({"key": key, "entries": self._collectGroupEntries(child, key)})
		return groups

	def _mergeSnapshotGroups(self, snapshot, direction=None):
		"""Integra a janela virtual atual na sequência conhecida."""
		if not self._historyGroups:
			self._historyGroups = list(snapshot)
		else:
			old_keys = [group["key"] for group in self._historyGroups]
			new_keys = [group["key"] for group in snapshot]
			old_set = set(old_keys)
			new_map = {group["key"]: group for group in snapshot}

			# Atualizar os grupos ainda presentes na árvore UIA (expansão/recolha).
			for index, group in enumerate(self._historyGroups):
				if group["key"] in new_map:
					self._historyGroups[index] = new_map[group["key"]]

			additions = [group for group in snapshot if group["key"] not in old_set]
			if direction is not None and direction < 0:
				first_common = next((i for i, key in enumerate(new_keys) if key in old_set), None)
				if first_common is not None:
					prefix = [g for g in snapshot[:first_common] if g["key"] not in old_set]
				else:
					prefix = additions
				if prefix:
					self._historyGroups = prefix + self._historyGroups
			elif direction is not None and direction > 0:
				last_common = next((i for i in range(len(new_keys) - 1, -1, -1) if new_keys[i] in old_set), None)
				if last_common is not None:
					suffix = [g for g in snapshot[last_common + 1:] if g["key"] not in old_set]
				else:
					suffix = additions
				if suffix:
					self._historyGroups.extend(suffix)
			else:
				if additions:
					self._historyGroups.extend(additions)

		self._items = [
			entry
			for group in self._historyGroups
			for entry in group["entries"]
		]
		return self._items

	def _resetHistory(self):
		self._generation += 1
		self._historyGroups = []
		self._items = []
		self._index = None
		self._selectedKey = None
		self._metadata = {}
		self._pendingStart = None
		self._scrollPending = False
		self._refreshPending = False
		self._boundaryRefreshNotBefore = 0.0
		self._textCursor = None
		self._textTimeline = None
		self._clear_inline_state(clear_cache=True)

	def _setScrollPercent(self, percent):
		container = self._locateScrollContainer()
		pattern = self._getScrollPattern()
		if container is None or pattern is None:
			return False
		try:
			# ScrollPattern funciona sem foco de teclado e evita anunciar o
			# contentor rolável como se fosse um item da conversa.
			pattern.SetScrollPercent(-1.0, float(percent))
			return True
		except Exception:
			return False

	# -- UIA: cursor TextInfo ------------------------------------------------

	def _text_line_from_cursor(self, cursor):
		try:
			text = cursor.text or ""
		except Exception:
			text = ""
		return text.replace("\r\n", "\n").replace("\r", "\n").strip()

	def _prepare_text_cursor(self, cursor):
		"""Devolve um cursor expandido para a linha atual, com texto visível.

		Um cursor NVDA/UIA recolhido em POSITION_FIRST ou POSITION_LAST tem
		``.text`` vazio. É obrigatório copiar e expandir para UNIT_LINE antes
		de validar ou falar a linha.
		"""
		try:
			probe = cursor.copy()
		except Exception:
			probe = cursor
		try:
			probe.expand(textInfos.UNIT_LINE)
		except Exception:
			pass
		line = self._text_line_from_cursor(probe)
		if line:
			return probe, line
		original = self._text_line_from_cursor(cursor)
		if original:
			return cursor, original
		return None, ""

	def _make_text_cursor(self, timeline, last):
		try:
			raw = timeline.makeTextInfo(
				textInfos.POSITION_LAST if last else textInfos.POSITION_FIRST
			)
		except Exception:
			return None, ""
		return self._prepare_text_cursor(raw)

	def _enter_text_timeline(self, timeline, last):
		cursor, line = self._make_text_cursor(timeline, last)
		if cursor is None:
			return False
		self._textTimeline = timeline
		self._textCursor = cursor
		self._clear_inline_state(clear_cache=True)
		self._api_active = False
		self._navigationActive = True
		if not last:
			# No início da cronologia, um botão pode preceder a primeira linha.
			try:
				buttons = self._ensure_inline_buttons()
			except Exception:
				buttons = []
			line_rect = self._line_rect(cursor)
			first_button = None
			if buttons and line_rect is not None:
				first_button = self._first_button_before(line_rect)
			if first_button is not None:
				self._inlineCurrent = first_button
				self._inlinePrevCursor = None
				self._announce_inline_button(first_button)
				return True
		try:
			speech.speakTextInfo(cursor, reason=_caret_reason())
		except Exception:
			if line:
				ui.message(line)
		return True

	# -- UIA: botões intercalados na cronologia (geometria + ExpandCollapse) --

	def _normalize_rect(self, value):
		"""Converte um retângulo UIA/NVDA para (esquerda, topo, largura, altura)."""
		if value is None:
			return None
		left = top = width = height = None
		if all(hasattr(value, name) for name in ("left", "top", "width", "height")):
			try:
				left = float(value.left)
				top = float(value.top)
				width = float(value.width)
				height = float(value.height)
			except Exception:
				return None
		else:
			try:
				if len(value) < 4:
					return None
				left, top, width, height = (
					float(value[0]), float(value[1]), float(value[2]), float(value[3])
				)
			except Exception:
				return None
		if not all(math.isfinite(number) for number in (left, top, width, height)):
			return None
		if width <= 0 or height <= 0:
			return None
		return (left, top, width, height)

	def _cursor_rects(self, cursor):
		"""Obtém os retângulos da linha atual sem percorrer a árvore UIA."""
		if cursor is None:
			return []
		rects = []
		try:
			raw_rects = getattr(cursor, "boundingRects", None)
		except Exception:
			raw_rects = None
		if raw_rects:
			try:
				items = list(raw_rects)
			except Exception:
				items = []
			for item in items:
				rect = self._normalize_rect(item)
				if rect is not None:
					rects.append(rect)
		if not rects:
			try:
				text_range = getattr(cursor, "_rangeObj", None)
				values = text_range.GetBoundingRectangles() if text_range is not None else None
			except Exception:
				values = None
			if values:
				try:
					values = list(values)
				except Exception:
					values = []
				for index in range(0, len(values) - 3, 4):
					rect = self._normalize_rect((
						values[index], values[index + 1], values[index + 2], values[index + 3]
					))
					if rect is not None:
						rects.append(rect)
		return rects

	def _line_rect(self, cursor):
		"""Retângulo união da linha do cursor (ou None sem geometria)."""
		rects = self._cursor_rects(cursor)
		if not rects:
			return None
		left = min(rect[0] for rect in rects)
		top = min(rect[1] for rect in rects)
		right = max(rect[0] + rect[2] for rect in rects)
		bottom = max(rect[1] + rect[3] for rect in rects)
		return (left, top, right - left, bottom - top)

	def _node_rect(self, obj):
		"""Lê a posição atual de um objeto NVDA/UIA (sem pesquisa na árvore)."""
		if obj is None:
			return None
		try:
			if getattr(obj, "isOffscreen", False) is True:
				return None
		except Exception:
			pass
		for attribute in ("location", "boundingRectangle"):
			try:
				value = getattr(obj, attribute, None)
			except Exception:
				value = None
			if callable(value):
				try:
					value = value()
				except Exception:
					value = None
			rect = self._normalize_rect(value)
			if rect is not None:
				return rect
		return None

	def _copy_text_cursor(self, cursor):
		if cursor is None:
			return None
		try:
			return cursor.copy()
		except Exception:
			return cursor

	def _peek_text_line(self, cursor, direction):
		"""Lê a linha seguinte/anterior numa cópia, sem alterar o cursor atual."""
		if cursor is None:
			return None, ""
		try:
			probe = cursor.copy()
		except Exception:
			probe = cursor
		for _ in range(8):
			try:
				before = probe.copy()
			except Exception:
				before = None
			try:
				moved = probe.move(textInfos.UNIT_LINE, direction)
			except Exception:
				return None, ""
			if not moved:
				return None, ""
			if before is not None:
				try:
					if probe.compareEndPoints(before, "startToStart") == 0:
						return None, ""
				except Exception:
					pass
			line = self._text_line_from_cursor(probe)
			if line:
				return probe, line
			prepared, prepared_line = self._prepare_text_cursor(probe)
			if prepared_line:
				return prepared, prepared_line
		return None, ""

	def _inline_before(self, first, second):
		"""Compara dois retângulos por ordem de leitura (cima para baixo, esquerda para direita)."""
		if first is None or second is None:
			return False
		first_top, first_bottom = first[1], first[1] + first[3]
		second_top, second_bottom = second[1], second[1] + second[3]
		tolerance = 2.0
		if first_bottom <= second_top + tolerance:
			return True
		if second_bottom <= first_top + tolerance:
			return False
		# Na mesma linha visual, a ordem é horizontal pela margem esquerda.
		if abs(first[0] - second[0]) > 0.5:
			return first[0] < second[0]
		if abs(first_top - second_top) > 0.5:
			return first_top < second_top
		return False

	def _compare_button_order(self, first, second):
		if self._inline_before(first.get("rect"), second.get("rect")):
			return -1
		if self._inline_before(second.get("rect"), first.get("rect")):
			return 1
		return 0

	def _same_inline_button(self, first, second):
		if first is second:
			return True
		if first is None or second is None:
			return False
		if first.get("obj") is not None and first.get("obj") is second.get("obj"):
			return True
		if first.get("aid") != second.get("aid") or first.get("name") != second.get("name"):
			return False
		first_rect = first.get("rect")
		second_rect = second.get("rect")
		if first_rect is None or second_rect is None:
			return False
		return all(abs(first_rect[i] - second_rect[i]) <= 3.0 for i in range(4))

	def _expand_collapse_pattern(self, obj):
		"""Devolve o padrão UIA ExpandCollapse de um objeto, ou None."""
		if obj is None:
			return None
		try:
			element = getattr(obj, "UIAElement", None)
		except Exception:
			element = None
		if element is None:
			return None
		pattern_id = getattr(UIAHandler, "UIA_ExpandCollapsePatternId", EXPAND_COLLAPSE_PATTERN_ID)
		try:
			pattern = element.GetCurrentPattern(pattern_id)
		except Exception:
			return None
		if pattern is None:
			return None
		interface = getattr(UIAHandler, "IUIAutomationExpandCollapsePattern", None)
		if interface is not None:
			try:
				query = getattr(pattern, "QueryInterface", None)
				if callable(query):
					pattern = query(interface)
			except Exception:
				return None
		if pattern is None or not hasattr(pattern, "Expand") or not hasattr(pattern, "Collapse"):
			return None
		try:
			int(pattern.CurrentExpandCollapseState)
		except Exception:
			return None
		return pattern

	def _node_is_expandable_button(self, node):
		if node is None:
			return False
		try:
			aid = getattr(node, "UIAAutomationId", "") or ""
		except Exception:
			aid = ""
		try:
			role = getattr(node, "role", None)
		except Exception:
			role = None
		if role != self._role("BUTTON") and aid not in ("trigger", "divider"):
			return False
		return self._expand_collapse_pattern(node) is not None

	def _discover_inline_buttons(self, timeline):
		"""Descobre botões ExpandCollapse dentro dos grupos do tempo visível.

		A pesquisa é limitada em grupos, nós, filhos e profundidade e só corre
		ao entrar na cronologia, ao alternar um botão ou ao atualizar conteúdo.
		"""
		if timeline is None:
			return []
		buttons = []
		seen = set()
		total = 0
		try:
			groups = self._children(timeline)[:self.INLINE_MAX_GROUPS]
		except Exception:
			groups = []
		for group in groups:
			if group is None:
				continue
			stack = [(group, 0)]
			group_nodes = 0
			while (
				stack
				and group_nodes < self.INLINE_MAX_NODES_PER_GROUP
				and total < self.INLINE_MAX_NODES
			):
				node, depth = stack.pop()
				if node is None:
					continue
				marker = id(node)
				if marker in seen:
					continue
				seen.add(marker)
				group_nodes += 1
				total += 1
				try:
					aid = getattr(node, "UIAAutomationId", "") or ""
				except Exception:
					aid = ""
				try:
					role = getattr(node, "role", None)
				except Exception:
					role = None
				if role == self._role("BUTTON") or aid in ("trigger", "divider"):
					if self._node_is_expandable_button(node):
						rect = self._node_rect(node)
						if rect is not None:
							try:
								name = (getattr(node, "name", "") or "").strip()
							except Exception:
								name = ""
							buttons.append({
								"obj": node,
								"aid": aid,
								"name": name,
								"rect": rect,
							})
						continue
				if depth >= self.INLINE_MAX_DEPTH:
					continue
				try:
					children = self._children(node)[:self.INLINE_MAX_CHILDREN]
				except Exception:
					children = []
				for child in reversed(children):
					stack.append((child, depth + 1))
		unique = []
		seen_keys = set()
		for button in buttons:
			key = (button["aid"], button["name"], tuple(round(value, 1) for value in button["rect"]))
			if key in seen_keys:
				continue
			seen_keys.add(key)
			unique.append(button)
		unique.sort(key=functools.cmp_to_key(self._compare_button_order))
		return unique

	def _update_inline_button_rects(self):
		"""Atualiza posição/nome dos botões já conhecidos sem percorrer a árvore."""
		for button in self._inlineButtons:
			obj = button.get("obj")
			rect = self._node_rect(obj)
			if rect is not None:
				button["rect"] = rect
			try:
				name = (getattr(obj, "name", "") or "").strip()
				if name:
					button["name"] = name
			except Exception:
				pass

	def _ensure_inline_buttons(self, refresh=False):
		timeline = self._textTimeline
		if timeline is None:
			timeline = self._locateTimeline()
			if timeline is not None:
				self._textTimeline = timeline
		if timeline is None:
			return []
		if refresh or not self._inlineCacheValid or self._inlineCacheTimeline is not timeline:
			self._inlineButtons = self._discover_inline_buttons(timeline)
			self._inlineCacheTimeline = timeline
			self._inlineCacheValid = True
			self._inlineScans += 1
		else:
			self._update_inline_button_rects()
		return self._inlineButtons

	def _inline_order(self):
		return sorted(self._inlineButtons, key=functools.cmp_to_key(self._compare_button_order))

	def _nearest_button_after(self, rect):
		for button in self._inline_order():
			if self._inline_before(rect, button.get("rect")):
				return button
		return None

	def _nearest_button_before(self, rect):
		for button in reversed(self._inline_order()):
			if self._inline_before(button.get("rect"), rect):
				return button
		return None

	def _first_button_before(self, rect):
		for button in self._inline_order():
			if self._inline_before(button.get("rect"), rect):
				return button
		return None

	def _button_state(self, button):
		if button is None:
			return None
		pattern = self._expand_collapse_pattern(button.get("obj"))
		if pattern is None:
			return None
		try:
			return int(pattern.CurrentExpandCollapseState)
		except Exception:
			return None

	def _button_display_name(self, button):
		if button is None:
			return _t("unnamed_button")
		name = (button.get("name") or "").strip()
		if not name:
			try:
				name = (getattr(button.get("obj"), "name", "") or "").strip()
			except Exception:
				name = ""
		if name:
			match = re.match(
				r"^(?:Racioc[ií]nio|Reasoning|Razonamiento)\s+(\d+)\s*s\b",
				name,
				flags=re.IGNORECASE,
			)
			if match:
				try:
					count = int(match.group(1))
				except Exception:
					count = 0
				if count == 1:
					duration = _t("one_second")
				elif count > 1:
					duration = _t("seconds", count=count)
				else:
					duration = ""
				label = _t("reasoning")
				return "%s, %s" % (label, duration) if duration else label
		return name or _t("unnamed_button")

	def _button_announcement(self, button, state=None):
		if state is None:
			state = self._button_state(button)
		state_keys = {
			0: "state_collapsed",
			1: "state_expanded",
			2: "state_partially",
			3: "state_leaf",
		}
		state_text = _t(state_keys.get(state, "state_unknown"))
		return _t(
			"button_announcement",
			name=self._button_display_name(button),
			role=_t("button"),
			state=state_text,
		)

	def _announce_inline_button(self, button):
		ui.message(self._button_announcement(button))

	def _refresh_inline_cache_preserving(self, button):
		self._invalidate_inline_cache()
		self._ensure_inline_buttons()
		if button is None:
			return None
		for candidate in self._inlineButtons:
			if self._same_inline_button(candidate, button):
				self._inlineCurrent = candidate
				return candidate
		old_rect = button.get("rect") or (0.0, 0.0, 0.0, 0.0)
		best = None
		best_distance = None
		for candidate in self._inlineButtons:
			if candidate.get("aid") != button.get("aid"):
				continue
			rect = candidate.get("rect") or old_rect
			distance = sum(abs(rect[i] - old_rect[i]) for i in range(4))
			if best is None or distance < best_distance:
				best = candidate
				best_distance = distance
		if best is not None:
			self._inlineCurrent = best
			return best
		self._inlineCurrent = button
		return button

	def _perform_expand_collapse(self, button):
		pattern = self._expand_collapse_pattern(button.get("obj"))
		if pattern is None:
			ui.message(_t("button_unsupported"))
			return None
		try:
			state = int(pattern.CurrentExpandCollapseState)
		except Exception:
			state = None
		if state == 1:
			action = "collapse"
			expected = 0
		elif state in (0, 2):
			action = "expand"
			expected = 1
		else:
			ui.message(_t("button_unsupported"))
			return None
		try:
			if action == "collapse":
				pattern.Collapse()
			else:
				pattern.Expand()
		except Exception:
			ui.message(_t("button_toggle_failed"))
			return None
		try:
			api.processPendingEvents()
		except Exception:
			pass
		try:
			fresh = int(pattern.CurrentExpandCollapseState)
		except Exception:
			fresh = None
		if fresh in (0, 1, 2) and fresh != state:
			return fresh
		return expected

	def _toggle_inline_button(self, button):
		"""Alterna o botão atual pelo padrão UIA sem mover o foco real."""
		if button is None:
			return False
		result = self._perform_expand_collapse(button)
		if result is None:
			return False
		matched = self._refresh_inline_cache_preserving(button)
		announce_button = matched or button
		if self._inlinePrevCursor is not None:
			self._textCursor = self._inlinePrevCursor
		if self._textCursor is None and self._textTimeline is not None:
			cursor, _line = self._make_text_cursor(self._textTimeline, False)
			if cursor is not None:
				self._textCursor = cursor
		ui.message(self._button_announcement(announce_button, result))
		return True

	def _enter_inline_button(self, candidate, direction):
		"""Coloca o cursor lógico sobre um botão, guardando a linha anterior."""
		if direction > 0:
			prev_cursor = self._copy_text_cursor(self._textCursor)
		else:
			prev_cursor, _prev_line = self._peek_text_line(self._textCursor, -1)
		self._inlineCurrent = candidate
		self._inlinePrevCursor = prev_cursor
		if prev_cursor is not None:
			self._textCursor = prev_cursor
		self._announce_inline_button(candidate)
		return True

	def _enter_adjacent_inline(self, button):
		self._inlineCurrent = button
		if self._inlinePrevCursor is not None:
			self._textCursor = self._inlinePrevCursor
		self._announce_inline_button(button)
		return True

	def _leave_inline_to_cursor(self, cursor, line=""):
		if cursor is None:
			return False
		if not line:
			line = self._text_line_from_cursor(cursor)
		self._inlineCurrent = None
		self._inlinePrevCursor = None
		self._textCursor = cursor
		try:
			speech.speakTextInfo(cursor, reason=_caret_reason())
		except Exception:
			if line:
				ui.message(line)
		return True

	def _move_from_text_line(self, direction):
		"""Move a partir de uma linha de texto, intercalando botões por geometria."""
		cursor = self._textCursor
		if cursor is None:
			return False
		line_rect = self._line_rect(cursor)
		if line_rect is None:
			return self._move_text_cursor(direction)
		self._ensure_inline_buttons()
		if not self._inlineButtons:
			return self._move_text_cursor(direction)
		if direction > 0:
			candidate = self._nearest_button_after(line_rect)
		else:
			candidate = self._nearest_button_before(line_rect)
		next_cursor, next_line = self._peek_text_line(cursor, direction)
		if candidate is None and direction > 0:
			if next_cursor is not None and next_line:
				return self._move_text_cursor(direction)
			# No limite inferior do texto pode ter surgido um botão novo (por
			# exemplo um indicador de atividade); atualizar uma vez, com limite
			# temporal. Para cima não repetimos a pesquisa: o topo é estável.
			now = time.monotonic()
			boundary_key = (line_rect, direction)
			if (
				self._inlineBoundaryScanKey != boundary_key
				or now - self._inlineBoundaryScanAt > 0.4
			):
				self._inlineBoundaryScanKey = boundary_key
				self._inlineBoundaryScanAt = now
				self._ensure_inline_buttons(refresh=True)
				candidate = self._nearest_button_after(line_rect)
		if candidate is None:
			return self._move_text_cursor(direction)
		if next_cursor is not None and next_line:
			next_rect = self._line_rect(next_cursor)
			if next_rect is None:
				return self._move_text_cursor(direction)
			candidate_first = self._inline_before(candidate.get("rect"), next_rect)
			line_first = self._inline_before(next_rect, candidate.get("rect"))
			if direction > 0:
				if not candidate_first or line_first:
					return self._move_text_cursor(direction)
			else:
				if candidate_first or not line_first:
					return self._move_text_cursor(direction)
		return self._enter_inline_button(candidate, direction)

	def _move_from_inline_button(self, direction):
		"""Move a partir de um botão para texto ou para o botão seguinte/anterior."""
		button = self._inlineCurrent
		if button is None:
			return False
		timeline = self._textTimeline
		if timeline is None:
			timeline = self._locateTimeline()
		if timeline is None:
			return False
		self._ensure_inline_buttons()
		current_rect = self._node_rect(button.get("obj"))
		if current_rect is not None:
			button["rect"] = current_rect
		ordered = self._inline_order()
		index = None
		for position, item in enumerate(ordered):
			if item is button or self._same_inline_button(item, button):
				index = position
				button = item
				self._inlineCurrent = item
				break
		next_button = ordered[index + 1] if index is not None and index + 1 < len(ordered) else None
		prev_button = ordered[index - 1] if index is not None and index > 0 else None
		if index is None:
			current_rect = button.get("rect")
			for item in ordered:
				if self._inline_before(current_rect, item.get("rect")):
					next_button = item
					break
			for item in reversed(ordered):
				if self._inline_before(item.get("rect"), current_rect):
					prev_button = item
					break
		if direction > 0:
			next_cursor = None
			next_line = ""
			if self._inlinePrevCursor is not None:
				next_cursor, next_line = self._peek_text_line(self._inlinePrevCursor, 1)
			else:
				fresh, fresh_line = self._make_text_cursor(timeline, False)
				if fresh is not None and fresh_line:
					fresh_rect = self._line_rect(fresh)
					if fresh_rect is None or self._inline_before(button.get("rect"), fresh_rect):
						next_cursor, next_line = fresh, fresh_line
			if next_cursor is not None and next_line:
				next_rect = self._line_rect(next_cursor)
				if next_button is not None and next_rect is not None:
					button_first = self._inline_before(next_button.get("rect"), next_rect)
					line_first = self._inline_before(next_rect, next_button.get("rect"))
					if button_first and not line_first:
						return self._enter_adjacent_inline(next_button)
				return self._leave_inline_to_cursor(next_cursor, next_line)
			if next_button is not None:
				return self._enter_adjacent_inline(next_button)
			if self._refresh_text_at_end():
				self._clear_inline_state()
				return True
			ui.message("Fim da cronologia.")
			return True
		if self._inlinePrevCursor is not None:
			prev_cursor = self._inlinePrevCursor
			prev_line = self._text_line_from_cursor(prev_cursor)
			prev_rect = self._line_rect(prev_cursor)
			if prev_button is not None and prev_rect is not None:
				line_first = self._inline_before(prev_rect, prev_button.get("rect"))
				button_first = self._inline_before(prev_button.get("rect"), prev_rect)
				if line_first and not button_first:
					return self._enter_adjacent_inline(prev_button)
			return self._leave_inline_to_cursor(prev_cursor, prev_line)
		if prev_button is not None:
			return self._enter_adjacent_inline(prev_button)
		ui.message("Início da cronologia.")
		return True

	def _start(self, last=False):
		self._cancel_api_for_uia()
		self._resetHistory()
		self._navigationActive = False
		try:
			timeline = self._locateTimeline()
		except Exception:
			timeline = None
		if timeline is None:
			self._fallback_to_api(last, "Cronologia UIA não encontrada.")
			return

		# Alt+1/Alt+2 mudam também o foco real: sair do campo editável
		# desativa a edição e deixa o NVDA operar em modo de navegação.
		# O cursor TextInfo abaixo continua a controlar a leitura da cronologia.
		self._setRealFocus(timeline)

		# Preferir o TextInfo UIA nativo (linha a linha, com a fala do NVDA).
		if self._enter_text_timeline(timeline, last):
			return

		# Alternativa: instantâneo dos grupos UIA visíveis.
		if not last:
			try:
				self._mergeSnapshotGroups(self._collectSnapshotGroups())
			except Exception:
				self._items = []
			if self._items:
				self._navigationActive = True
				self._index = 0
				self._selectedKey = self._items[0]["key"]
				self._announceEntry(self._items[0])
				return
			self._fallback_to_api(False, "A cronologia UIA não expôs texto.")
			return

		self._navigationActive = True
		self._pendingStart = True
		if not self._setScrollPercent(100.0):
			self._finishStart(True)
			return
		core.callLater(self.SCROLL_SETTLE_MS, self._finishStart, True)

	def _cancel_api_for_uia(self):
		"""Cancela a API antes de tentar novamente a cronologia UIA."""
		self._timeline_load_generation += 1
		self._timeline_loading = False
		self._stop_polling()
		self._api_active = False
		self._poll_in_flight = False
		self._api_items = []
		self._api_index = 0
		self._api_fingerprint = None
		self._last_busy = None
		self._pending_new = 0

	def _latestReadableIndex(self):
		"""Escolhe conteúdo útil no fim, nunca apenas um rótulo de estado."""
		status_labels = {
			"pensando", "trabalhando", "thinking", "working",
			"a pensar", "a trabalhar",
		}

		# Primeiro, texto real da resposta mais recente.
		for group in reversed(self._historyGroups):
			group_key = group["key"]
			if not group_key.startswith("tail-msg_"):
				continue
			candidates = [
				i for i, entry in enumerate(self._items)
				if entry["key"][0] == group_key
				and entry.get("text")
				and entry.get("text", "").strip().casefold() not in status_labels
				and entry.get("role") not in (
					self._role("BUTTON"), self._role("LINK")
				)
				and entry.get("aid") not in ("verb", "copy", "trigger")
			]
			if candidates:
				return candidates[-1]

		# Enquanto trabalha, cair no botão da atividade mais recente.
		for group in reversed(self._historyGroups):
			group_key = group["key"]
			if not group_key.startswith("c-call-"):
				continue
			candidates = [
				i for i, entry in enumerate(self._items)
				if entry["key"][0] == group_key
				and entry.get("aid") == "trigger"
				and entry.get("focusable")
			]
			if candidates:
				return candidates[-1]

		# Caso contrário, o comentário mais recente do assistente.
		for group in reversed(self._historyGroups):
			group_key = group["key"]
			if not group_key.startswith("t-msg_"):
				continue
			candidates = [
				i for i, entry in enumerate(self._items)
				if entry["key"][0] == group_key
				and entry.get("text")
				and entry.get("role") not in (
					self._role("BUTTON"), self._role("LINK")
				)
				and entry.get("aid") not in ("verb", "copy", "trigger")
			]
			if candidates:
				return candidates[-1]

		for group in reversed(self._historyGroups):
			group_key = group["key"]
			if not group_key.startswith("th-msg_"):
				continue
			candidates = [
				i for i, entry in enumerate(self._items)
				if entry["key"][0] == group_key
				and entry.get("aid") == "trigger"
				and entry.get("focusable")
			]
			if candidates:
				return candidates[-1]

		return len(self._items) - 1

	def _finishStart(self, last):
		if self._pendingStart is None:
			return
		self._pendingStart = None
		if not self._navigationActive or self._api_active or self._timeline_loading:
			return
		try:
			self._mergeSnapshotGroups(self._collectSnapshotGroups())
		except Exception:
			pass
		if not self._items:
			self._fallback_to_api(True, "A cronologia UIA não expôs texto.")
			return
		self._index = self._latestReadableIndex() if last else 0
		self._selectedKey = self._items[self._index]["key"]
		self._announceEntry(self._items[self._index])

	def _setRealFocus(self, obj):
		"""Move o foco real do Windows e processa já a mudança no NVDA."""
		focused = False
		try:
			obj.setFocus()
			focused = True
		except Exception:
			try:
				obj.UIAElement.SetFocus()
				focused = True
			except Exception:
				return False
		try:
			api.processPendingEvents()
		except Exception:
			pass
		try:
			current = api.getFocusObject()
			if current != obj:
				api.setFocusObject(obj)
		except Exception:
			pass
		return focused

	def _announceEntry(self, entry, prefix=""):
		"""Anuncia o item lógico sem mover o foco real do Windows/UIA."""
		if entry:
			text = entry.get("text", "")
			if text:
				if prefix:
					ui.message("%s: %s" % (prefix, text))
				else:
					ui.message(text)

	def _reindexSelected(self, selected_key):
		if selected_key is None:
			return False
		for index, entry in enumerate(self._items):
			if entry["key"] == selected_key:
				self._index = index
				self._selectedKey = selected_key
				return True
		return False

	def _refreshAtEnd(self, generation):
		if generation != self._generation:
			return
		self._refreshPending = False
		if not self._navigationActive or self._api_active or self._textCursor is not None:
			return
		self._advanceAtEnd()

	def _advanceAtEnd(self):
		selected = self._selectedKey
		if selected is None:
			return False

		# Atualizar o fim renderizado (inclui alterações à última resposta).
		try:
			snapshot = self._collectSnapshotGroups()
		except Exception:
			snapshot = []
		self._mergeSnapshotGroups(snapshot, direction=1)
		if not self._reindexSelected(selected):
			return False

		target = self._index + 1
		if target < len(self._items):
			self._index = target
			self._selectedKey = self._items[target]["key"]
			self._announceEntry(self._items[target])
			return True

		# Só é seguro pedir conteúdo antigo se a posição não estiver no fim.
		percent = self._scrollPercent()
		if percent is not None and percent < 99.5:
			return None
		return False

	def _afterScroll(self, direction, old_percent, old_selected, generation):
		if generation != self._generation:
			return
		self._scrollPending = False
		if not self._navigationActive or self._api_active or self._textCursor is not None:
			return
		before = len(self._historyGroups)
		try:
			snapshot = self._collectSnapshotGroups(only_new=True)
		except Exception:
			snapshot = []
		self._mergeSnapshotGroups(snapshot, direction)
		added = len(self._historyGroups) - before
		if added <= 0:
			return
		self._reindexSelected(old_selected)
		if self._index is None:
			self._index = 0 if direction > 0 else len(self._items) - 1
		target = self._index + direction
		if target < 0 or target >= len(self._items):
			return
		self._index = target
		self._selectedKey = self._items[target]["key"]
		self._announceEntry(self._items[target])

	def _scrollPage(self, direction, gesture):
		if self._scrollPending:
			return
		pattern = self._getScrollPattern()
		container = self._locateScrollContainer()
		old_percent = self._scrollPercent()
		old_selected = self._selectedKey
		generation = self._generation
		self._scrollPending = True
		if pattern is None or container is None:
			self._scrollPending = True
			core.callLater(
				self.SCROLL_SETTLE_MS,
				self._afterScroll, direction, old_percent, old_selected, generation,
			)
			return
		try:
			if direction < 0:
				pattern.Scroll(UIAHandler.ScrollAmount_NoAmount, UIAHandler.ScrollAmount_LargeDecrement)
			else:
				pattern.Scroll(UIAHandler.ScrollAmount_NoAmount, UIAHandler.ScrollAmount_LargeIncrement)
		except Exception:
			core.callLater(
				self.SCROLL_SETTLE_MS,
				self._afterScroll, direction, old_percent, old_selected, generation,
			)
			return
		core.callLater(
			self.SCROLL_SETTLE_MS,
			self._afterScroll, direction, old_percent, old_selected, generation,
		)

	# -- UIA: movimento TextInfo e fallback de instantâneo ------------------

	def _text_boundary(self, direction, fallback_cursor):
		# Restaurar primeiro a linha antes de comparar com o fim atual do
		# documento (o cursor tentado pode ter ficado num intervalo vazio).
		if fallback_cursor is not None:
			self._textCursor = fallback_cursor
		if direction > 0:
			if self._refresh_text_at_end():
				return True
			ui.message("Fim da cronologia.")
		else:
			ui.message("Início da cronologia.")
		return True

	def _refresh_text_at_end(self):
		timeline = self._textTimeline or self._locateTimeline()
		if timeline is None:
			return False
		new_cursor, new_line = self._make_text_cursor(timeline, True)
		if new_cursor is None or not new_line:
			return False
		old_line = self._text_line_from_cursor(self._textCursor) if self._textCursor is not None else ""
		changed = new_line != old_line
		after = changed
		if self._textCursor is not None:
			try:
				after = new_cursor.compareEndPoints(self._textCursor, "startToStart") > 0
			except Exception:
				after = changed
		if not after and not changed:
			return False
		self._textCursor = new_cursor
		self._textTimeline = timeline
		self._invalidate_inline_cache()
		try:
			speech.speakTextInfo(new_cursor, reason=_caret_reason())
		except Exception:
			ui.message(new_line)
		return True

	def _move_text_cursor(self, direction):
		"""Move o cursor TextInfo uma linha; devolve False se falhar."""
		cursor = self._textCursor
		if cursor is None:
			return False
		try:
			before = cursor.copy()
		except Exception:
			before = None
		try:
			moved = cursor.move(textInfos.UNIT_LINE, direction)
		except Exception:
			return False
		if not moved:
			return self._text_boundary(direction, before)

		# Alguns fornecedores devolvem 1 mesmo quando o cursor não mudou.
		if before is not None:
			try:
				if cursor.compareEndPoints(before, "startToStart") == 0:
					return self._text_boundary(direction, before)
			except Exception:
				pass

		line = self._text_line_from_cursor(cursor)
		if line:
			try:
				speech.speakTextInfo(cursor, reason=_caret_reason())
			except Exception:
				ui.message(line)
			return True

		# Ignorar linhas vazias (incluindo o intervalo vazio depois da última
		# linha devolvido por alguns fornecedores UIA).
		current = cursor
		for _ in range(8):
			try:
				before_step = current.copy()
			except Exception:
				before_step = None
			try:
				more = current.move(textInfos.UNIT_LINE, direction)
			except Exception:
				more = 0
			if not more:
				break
			if before_step is not None:
				try:
					if current.compareEndPoints(before_step, "startToStart") == 0:
						break
				except Exception:
					pass
			line = self._text_line_from_cursor(current)
			if line:
				self._textCursor = current
				try:
					speech.speakTextInfo(current, reason=_caret_reason())
				except Exception:
					ui.message(line)
				return True
		return self._text_boundary(direction, before)

	def _drop_to_snapshot(self, direction):
		"""Se o TextInfo falhar, continuar com o instantâneo ou a API."""
		self._textCursor = None
		self._textTimeline = None
		self._clear_inline_state(clear_cache=True)
		try:
			self._mergeSnapshotGroups(self._collectSnapshotGroups())
		except Exception:
			self._items = []
		if self._items:
			self._index = 0 if direction > 0 else len(self._items) - 1
			self._selectedKey = self._items[self._index]["key"]
			self._announceEntry(self._items[self._index])
			return
		self._fallback_to_api(direction > 0, "O cursor TextInfo falhou.")

	def _announce_prompt_history(self):
		"""Anuncia o texto que o OpenCode acabou de recuperar do histórico."""
		field = self._find_by_automation_id("q-input")
		if field is None:
			try:
				field = api.getFocusObject()
			except Exception:
				field = None
		if field is None or not self._isPromptContext(field):
			return
		value = ""
		for attribute in ("value", "windowText"):
			try:
				candidate = getattr(field, attribute, None)
				if candidate:
					value = str(candidate)
					break
			except Exception:
				pass
		if not value:
			try:
				value = str(field.makeTextInfo(textInfos.POSITION_ALL).text or "")
			except Exception:
				pass
		if not value:
			try:
				value = str(field.UIAElement.GetCurrentPropertyValue(UIAHandler.UIA_ValueValuePropertyId) or "")
			except Exception:
				pass
		if value.strip():
			ui.message(value)
		else:
			ui.message("Caixa de escrita vazia.")

	def _move(self, gesture, direction):
		# Interactive questions take priority over timeline navigation.
		try:
			focus = api.getFocusObject()
			# Na prompt, setas simples continuam a percorrer o histórico nativo
			# do OpenCode. Depois anunciamos o texto recuperado para o NVDA.
			# Ctrl+Seta não corresponde a estes gestos e fica nativo para
			# percorrer linhas/parágrafos dentro da prompt.
			if self._isPromptContext(focus) and not self._navigationActive:
				gesture.send()
				core.callLater(120, self._announce_prompt_history)
				return
		except Exception:
			pass
		if self._questionMove(direction):
			return
		# A navegação é um modo explícito: depois de Alt+1/Alt+2 as setas
		# pertencem à cronologia, independentemente do foco do Windows.
		if not self._navigationActive:
			gesture.send()
			return
		if self._api_active:
			self._api_move(direction)
			return
		if self._timeline_loading:
			return
		if self._textCursor is not None:
			try:
				if self._inlineCurrent is not None:
					handled = self._move_from_inline_button(direction)
				else:
					handled = self._move_from_text_line(direction)
			except Exception:
				handled = False
			if not handled:
				self._drop_to_snapshot(direction)
			return
		if self._pendingStart is not None:
			return
		if not self._items:
			self._fallback_to_api(direction > 0, "A cronologia UIA não expôs itens.")
			return
		if self._index is None:
			self._index = 0 if direction > 0 else len(self._items) - 1

		# Novas linhas de atividade podem surgir depois do Alt+1. Ao chegar ao
		# limite, agendar uma atualização única fora do manipulador da tecla.
		if direction > 0 and self._index >= len(self._items) - 1:
			now = time.monotonic()
			if not self._refreshPending and now >= self._boundaryRefreshNotBefore:
				self._refreshPending = True
				self._boundaryRefreshNotBefore = now + 0.35
				core.callLater(0, self._refreshAtEnd, self._generation)
			return

		target = self._index + direction
		if target < 0:
			self._scrollPage(direction, gesture)
			return
		if target >= len(self._items):
			return
		self._index = target
		self._selectedKey = self._items[target]["key"]
		self._announceEntry(self._items[target])

	def _trigger_from_cursor(self):
		"""Encontra o botão «trigger» sob a linha atual do cursor TextInfo."""
		cursor = self._textCursor
		if cursor is None:
			return None
		candidates = []
		try:
			obj = getattr(cursor, "NVDAObjectAtStart", None)
			if obj is not None:
				candidates.append(obj)
		except Exception:
			pass
		try:
			raw = getattr(cursor, "UIAElementAtStart", None)
		except Exception:
			raw = None
		if raw is not None:
			if hasattr(raw, "parent") or hasattr(raw, "UIAAutomationId"):
				candidates.append(raw)
			else:
				try:
					from NVDAObjects.UIA import UIA
					candidates.append(UIA(UIAElement=raw))
				except Exception:
					pass
		for candidate in candidates:
			trigger = self._ancestorWithId(candidate, "trigger")
			if trigger is not None:
				return trigger
		return None

	def _refreshAfterExpansion(self):
		if not self._navigationActive:
			return
		if self._textCursor is not None:
			return
		selected = self._selectedKey
		try:
			self._mergeSnapshotGroups(self._collectSnapshotGroups())
		except Exception:
			return
		if selected is not None:
			for i, entry in enumerate(self._items):
				if entry["key"] == selected:
					self._index = i
					break

	# -- API: cronologia virtual de recurso ---------------------------------

	def _begin_timeline_load(self, go_to_end=False):
		"""Carrega a conversa numa thread para nunca bloquear o NVDA."""
		if self._timeline_loading:
			ui.message("A cronologia ainda está a carregar.")
			return
		session_id = self._resolve_session(announce=False)
		if not session_id:
			self._navigationActive = False
			ui.message(
				"Não foi possível identificar a sessão atual. "
				"Usa Alt+6 para escolher explicitamente uma sessão."
			)
			return
		self._timeline_loading = True
		self._navigationActive = True
		self._api_active = False
		self._timeline_load_generation += 1
		generation = self._timeline_load_generation
		ui.message("A carregar a cronologia do OpenCode.")

		def worker():
			try:
				connected = self.api.discover(force=True)
				messages = self.api.messages(session_id) if connected else []
				busy = session_id in (self.api.active() or {}) if connected else False
				session = self.api.session(session_id) or {} if connected else {}
				items = build_items(messages)
				fp = fingerprint(messages)
				updated = (session.get("time") or {}).get("updated")
				result = (connected, items, fp, busy, updated)
			except Exception:
				result = (False, [], None, False, None)
			self._dispatch_to_ui(
				self._finish_timeline_load, session_id, go_to_end, generation, result
			)

		threading.Thread(target=worker, name="OpenCodeNVDA-load", daemon=True).start()

	def _finish_timeline_load(self, session_id, go_to_end, generation, result):
		"""Aplica o resultado da thread no ciclo principal do NVDA."""
		if generation != self._timeline_load_generation:
			return
		self._timeline_loading = False
		if session_id != self._session_id:
			return
		connected, items, fp, busy, updated = result
		if not connected:
			self._navigationActive = False
			self._api_active = False
			ui.message(
				"A árvore de acessibilidade não expôs texto e não foi possível "
				"contactar o servidor local do OpenCode."
			)
			return
		if not items:
			self._navigationActive = False
			self._api_active = False
			ui.message("A cronologia está vazia ou não pôde ser lida.")
			return
		self._api_items = items
		self._api_fingerprint = fp
		self._last_updated = updated
		self._last_busy = busy
		self._pending_new = 0
		self._textCursor = None
		self._textTimeline = None
		self._items = []
		self._api_active = True
		self._navigationActive = True
		if go_to_end:
			target = len(items) - 1
			for position in range(len(items) - 1, -1, -1):
				if items[position]["kind"] == "resposta":
					target = position
					break
			self._api_index = target
			prefix = "Último"
		else:
			self._api_index = 0
			prefix = ""
		self._start_polling()
		ui.message("Cronologia do OpenCode via API local, %d itens." % len(items))
		self._announce_current(prefix=prefix)

	def _load_items(self, announce_errors=True):
		"""Lê as mensagens e reconstrói a cronologia virtual da API."""
		session_id = self._resolve_session(announce=announce_errors)
		if not session_id:
			return False
		messages = self.api.messages(session_id)
		new_fingerprint = fingerprint(messages)
		if new_fingerprint == self._api_fingerprint:
			return True
		items = build_items(messages)
		if not items:
			if announce_errors:
				ui.message("A cronologia está vazia ou não pôde ser lida.")
			self._api_items = []
			self._api_fingerprint = new_fingerprint
			return False
		previous_key = None
		if self._api_items and 0 <= self._api_index < len(self._api_items):
			previous_key = self._api_items[self._api_index].get("key")
		self._api_items = items
		self._api_fingerprint = new_fingerprint
		if previous_key:
			for position, item in enumerate(items):
				if item.get("key") == previous_key:
					self._api_index = position
					break
		return True

	def _at_end(self):
		return self._api_index >= len(self._api_items) - 1

	def _announce_current(self, prefix=""):
		if not self._api_items or not (0 <= self._api_index < len(self._api_items)):
			ui.message("Sem itens na cronologia.")
			return
		item = self._api_items[self._api_index]
		position = "%d de %d" % (self._api_index + 1, len(self._api_items))
		if prefix:
			ui.message("%s %s, %s: %s" % (prefix, position, item["label"], item["text"]))
		else:
			ui.message("%s, %s: %s" % (position, item["label"], item["text"]))

	def _start_polling(self):
		self._stop_polling()
		self._schedule_polling()

	def _schedule_polling(self):
		if not self._api_active:
			return
		self._poll_handle = core.callLater(POLL_MS, self._on_poll)

	def _stop_polling(self):
		if self._poll_handle is not None:
			try:
				self._poll_handle.Stop()
			except Exception:
				pass
			self._poll_handle = None

	def _on_poll(self):
		"""Inicia a atualização fora do ciclo principal do NVDA."""
		self._poll_handle = None
		if not self._api_active:
			return
		if not self._poll_in_flight:
			self._poll_in_flight = True
			session_id = self._session_id

			def worker():
				try:
					session = self.api.session(session_id) or {}
					updated = (session.get("time") or {}).get("updated")
					messages = self.api.messages(session_id)
					busy = session_id in (self.api.active() or {})
					items = build_items(messages)
					fp = fingerprint(messages)
					result = (updated, items, fp, busy)
				except Exception:
					result = None
				self._dispatch_to_ui(self._apply_poll_result, session_id, result)

			threading.Thread(target=worker, name="OpenCodeNVDA-poll", daemon=True).start()
		self._schedule_polling()

	def _apply_poll_result(self, session_id, result):
		"""Aplica a atualização obtida em background, sem chamadas HTTP."""
		self._poll_in_flight = False
		if not self._api_active or session_id != self._session_id or result is None:
			return
		updated, items, new_fingerprint, busy_now = result
		if updated == self._last_updated and new_fingerprint == self._api_fingerprint:
			return
		self._last_updated = updated
		if new_fingerprint == self._api_fingerprint or not items:
			return
		before = len(self._api_items)
		was_at_end = self._at_end()
		previous_key = None
		if self._api_items and 0 <= self._api_index < len(self._api_items):
			previous_key = self._api_items[self._api_index].get("key")
		self._api_items = items
		self._api_fingerprint = new_fingerprint
		if previous_key:
			for position, item in enumerate(items):
				if item.get("key") == previous_key:
					self._api_index = position
					break
		added = max(0, len(items) - before)
		finished_turn = bool(self._last_busy) and not busy_now
		self._last_busy = busy_now
		if not self._app_is_foreground() or added <= 0:
			return
		if not was_at_end:
			self._pending_new += added
			return
		self._api_index = len(items) - 1
		if finished_turn:
			self._announce_current(prefix="Concluído")
			ui.message("Resposta concluída.")
		else:
			self._announce_current(prefix="Novo")

	def _refresh_live(self):
		"""Atualização síncrona da cronologia API (usada em testes)."""
		if not self._api_active:
			return
		session_id = self._resolve_session(announce=False)
		if not session_id or session_id != self._session_id:
			return
		session = self.api.session(session_id) or {}
		updated = (session.get("time") or {}).get("updated")
		if updated == self._last_updated:
			return
		self._last_updated = updated
		messages = self.api.messages(session_id)
		new_fingerprint = fingerprint(messages)
		if new_fingerprint == self._api_fingerprint:
			return
		before = len(self._api_items)
		was_at_end = self._at_end()
		busy_now = bool(self.api.active())
		items = build_items(messages)
		if not items:
			return
		previous_key = None
		if self._api_items and 0 <= self._api_index < len(self._api_items):
			previous_key = self._api_items[self._api_index].get("key")
		self._api_items = items
		self._api_fingerprint = new_fingerprint
		if previous_key:
			for position, item in enumerate(items):
				if item.get("key") == previous_key:
					self._api_index = position
					break
		added = len(items) - before
		finished_turn = bool(self._last_busy) and not busy_now
		self._last_busy = busy_now
		if not self._app_is_foreground() or added <= 0:
			return
		if not was_at_end:
			self._pending_new += added
			return
		self._api_index = len(items) - 1
		if finished_turn:
			self._announce_current(prefix="Concluído")
			ui.message("Resposta concluída.")
		else:
			self._announce_current(prefix="Novo")

	def _move_to(self, index, announce=True):
		if 0 <= index < len(self._api_items):
			self._api_index = index
			if announce:
				self._announce_current()

	def _ensure_ready(self):
		"""Prepara a cronologia API; devolve True se houver itens."""
		if not self.api.discover():
			ui.message(
				"Servidor local do OpenCode não encontrado. "
				"Abre o OpenCode Desktop e tenta novamente."
			)
			return False
		if not self._session_id:
			self._session_id = self._resolve_session(announce=True)
			if not self._session_id:
				return False
		if not self._load_items():
			return False
		session = self.api.session(self._session_id) or {}
		self._last_updated = (session.get("time") or {}).get("updated")
		self._api_active = True
		self._navigationActive = True
		self._textCursor = None
		self._textTimeline = None
		self._last_busy = bool(self.api.active())
		self._pending_new = 0
		return bool(self._api_items)

	def _api_move(self, direction):
		if not self._api_items:
			self._load_items()
		if not self._api_items:
			return False
		if direction > 0:
			if self._api_index >= len(self._api_items) - 1:
				total = len(self._api_items)
				if self._load_items() and len(self._api_items) > total:
					self._api_index = len(self._api_items) - 1
					self._announce_current(prefix="Novo")
					return True
				ui.message("Fim da cronologia.")
				return True
			self._api_index += 1
			self._announce_current()
			return True
		if self._api_index <= 0:
			ui.message("Início da cronologia.")
			return True
		self._api_index -= 1
		self._announce_current()
		return True

	def _api_read_detail(self):
		if not self._api_items or not (0 <= self._api_index < len(self._api_items)):
			ui.message("Sem itens na cronologia.")
			return
		item = self._api_items[self._api_index]
		detail = item.get("detail") or ""
		if not detail or detail == item.get("text"):
			ui.message("Sem detalhes adicionais.")
			return
		if len(detail) > 800:
			ui.browseableMessage(detail, title="Detalhes: %s" % item.get("label", ""))
		else:
			ui.message(detail)

	# -- comandos de navegação ----------------------------------------------

	def script_timelineStart(self, gesture):
		"""Entra na cronologia acessível no primeiro item."""
		self._start(False)

	def script_timelineEnd(self, gesture):
		"""Vai para a resposta mais recente da cronologia."""
		self._start(True)

	def script_focusPrompt(self, gesture):
		"""Sai da cronologia e coloca o foco no editor de escrita."""
		self._deactivate_all()
		prompt = self._boundedFind("prompt")
		if prompt is None:
			prompt = self._find_by_automation_id("prompt")
		if prompt is None:
			prompt = self._find_by_automation_id("composer")
		if prompt is None:
			gesture.send()
			return

		# Preferir o campo editável real (q-input) ao contentor prompt.
		# Assim, as setas ficam sob controlo nativo do editor e o NVDA
		# anuncia o texto/caret enquanto o utilizador escreve.
		editable = self._find_by_automation_id("q-input", root=prompt)
		if editable is None:
			queue = [prompt]
			seen = set()
			while queue and len(seen) < self.MAX_SEARCH_NODES:
				obj = queue.pop(0)
				if obj is None or id(obj) in seen:
					continue
				seen.add(id(obj))
				try:
					if obj.role == self._role("EDITABLETEXT"):
						editable = obj
						break
				except Exception:
					pass
				queue.extend(self._children(obj))
		if editable is None:
			editable = prompt
		if not self._setRealFocus(editable):
			gesture.send()

	def script_exitTimeline(self, gesture):
		"""Termina a navegação na cronologia ou fecha o selector de sessões."""
		if self._session_switcher_active:
			self._session_switcher_active = False
			self._session_switcher_results = []
			self._session_switcher_index = -1
			gesture.send()
			ui.message("Pesquisa de sessões fechada.")
			return
		if not self._navigationActive:
			gesture.send()
			return
		loading = self._timeline_loading
		# Guardar a referência ao editor antes de limpar o estado da cronologia.
		# A procura global é importante: rootNVDAObject pode estar limitado
		# ao link/linha actualmente focado e não conter o campo de escrita.
		editable = self._find_by_automation_id("q-input")
		if editable is None:
			prompt = self._find_by_automation_id("prompt")
			if prompt is None:
				prompt = self._find_by_automation_id("composer")
			if prompt is not None:
				editable = self._find_by_automation_id("q-input", root=prompt)
				if editable is None:
					queue = [prompt]
					seen = set()
					while queue and len(seen) < self.MAX_SEARCH_NODES:
						obj = queue.pop(0)
						if obj is None or id(obj) in seen:
							continue
						seen.add(id(obj))
						try:
							if obj.role == self._role("EDITABLETEXT"):
								editable = obj
								break
						except Exception:
							pass
						queue.extend(self._children(obj))
		self._deactivate_all()
		# Sair da cronologia significa devolver o foco real ao campo editável.
		# Assim Enter não activa acidentalmente uma ligação da resposta e as
		# setas recuperam o histórico nativo de prompts do OpenCode.
		focus_restored = bool(editable is not None and self._setRealFocus(editable))
		if focus_restored:
			try:
				focus_restored = self._isPromptContext(api.getFocusObject())
			except Exception:
				focus_restored = False
		if loading:
			ui.message("Carregamento da cronologia cancelado.")
		else:
			ui.message("Navegação da cronologia terminada.")
		if focus_restored:
			ui.message("Foco devolvido à escrita.")
		else:
			ui.message("Não consegui localizar o campo de escrita; o foco pode continuar na cronologia.")

	def script_timelineNext(self, gesture):
		"""Avança para a linha/item seguinte ou sessão seguinte."""
		if self._session_switcher_active:
			self._move_session_switcher(1)
			return
		self._move(gesture, 1)

	def script_timelinePrevious(self, gesture):
		"""Recua para a linha/item anterior ou sessão anterior."""
		if self._session_switcher_active:
			self._move_session_switcher(-1)
			return
		self._move(gesture, -1)

	def script_timelineSpace(self, gesture):
		if self._questionSelect():
			return
		"""Expande a atividade na linha atual ou lê os detalhes do item API."""
		if not self._navigationActive:
			gesture.send()
			return
		if self._api_active:
			self._api_read_detail()
			return
		if self._textCursor is not None:
			if self._inlineCurrent is not None:
				self._toggle_inline_button(self._inlineCurrent)
				return
			trigger = self._trigger_from_cursor()
			if trigger is not None:
				try:
					name = (getattr(trigger, "name", "") or "").strip()
				except Exception:
					name = ""
				button = {
					"obj": trigger,
					"aid": "trigger",
					"name": name,
					"rect": self._node_rect(trigger),
				}
				pattern = self._expand_collapse_pattern(trigger)
				if pattern is not None:
					result = self._perform_expand_collapse(button)
					if result is not None:
						self._invalidate_inline_cache()
						ui.message(self._button_announcement(button, result))
					return
				# Recurso de compatibilidade para objetos sem ExpandCollapse.
				try:
					self._setRealFocus(trigger)
				except Exception:
					pass
				gesture.send()
				core.callLater(self.SCROLL_SETTLE_MS, self._refreshAfterExpansion)
			return
		if self._index is None or not (0 <= self._index < len(self._items)):
			return
		entry = self._items[self._index]
		if entry["role"] == self._role("BUTTON") and entry["aid"] == "trigger":
			try:
				entry["obj"].setFocus()
				gesture.send()
				self._selectedKey = entry["key"]
				core.callLater(self.SCROLL_SETTLE_MS, self._refreshAfterExpansion)
			except Exception:
				ui.message(entry.get("text", ""))
			return
		if entry["role"] in (self._role("BUTTON"), self._role("LINK")):
			try:
				entry["obj"].setFocus()
				gesture.send()
			except Exception:
				pass

	def script_readDetail(self, gesture):
		"""Alias de espaço: lê os detalhes do item atual."""
		self.script_timelineSpace(gesture)

	def script_firstItem(self, gesture):
		"""Vai para o primeiro item da cronologia."""
		if not self._navigationActive:
			gesture.send()
			return
		if self._api_active:
			if self._api_items:
				self._api_index = 0
				self._announce_current(prefix="Primeiro")
			return
		if self._textCursor is not None:
			timeline = self._textTimeline or self._locateTimeline()
			if timeline is not None:
				cursor, line = self._make_text_cursor(timeline, False)
				if cursor is not None:
					self._textCursor = cursor
					self._textTimeline = timeline
					self._clear_inline_state(clear_cache=True)
					try:
						buttons = self._ensure_inline_buttons()
					except Exception:
						buttons = []
					line_rect = self._line_rect(cursor)
					first_button = None
					if buttons and line_rect is not None:
						first_button = self._first_button_before(line_rect)
					if first_button is not None:
						self._inlineCurrent = first_button
						self._inlinePrevCursor = None
						self._announce_inline_button(first_button)
						return
					try:
						speech.speakTextInfo(cursor, reason=_caret_reason())
					except Exception:
						ui.message(line)
					return
			ui.message("Não foi possível reposicionar o cursor de texto.")
			return
		if not self._items:
			self._mergeSnapshotGroups(self._collectSnapshotGroups())
		if self._items:
			self._index = 0
			self._selectedKey = self._items[0]["key"]
			self._announceEntry(self._items[0])

	def script_lastItem(self, gesture):
		"""Vai para o último item da cronologia."""
		if not self._navigationActive:
			gesture.send()
			return
		if self._api_active:
			if self._api_items:
				self._api_index = len(self._api_items) - 1
				self._announce_current(prefix="Último")
			return
		if self._textCursor is not None:
			timeline = self._textTimeline or self._locateTimeline()
			if timeline is not None:
				cursor, line = self._make_text_cursor(timeline, True)
				if cursor is not None:
					self._textCursor = cursor
					self._textTimeline = timeline
					self._clear_inline_state(clear_cache=True)
					try:
						speech.speakTextInfo(cursor, reason=_caret_reason())
					except Exception:
						ui.message(line)
					return
			ui.message("Não foi possível reposicionar o cursor de texto.")
			return
		if not self._items:
			self._mergeSnapshotGroups(self._collectSnapshotGroups())
		if self._items:
			self._index = len(self._items) - 1
			self._selectedKey = self._items[self._index]["key"]
			self._announceEntry(self._items[self._index])

	def _actionable_from_cursor(self):
		"""Resolve um link/botao a partir dos objetos embutidos na linha atual."""
		cursor = self._textCursor
		if cursor is None:
			return None
		# Primeiro: o NVDA pode expor o objeto incorporado nos extremos do
		# TextInfo. Subir apenas a cadeia de pais e barato e nao percorre a UIA.
		for attr in ("NVDAObjectAtStart", "NVDAObjectAtEnd"):
			try:
				obj = getattr(cursor, attr, None)
			except Exception:
				obj = None
			seen = set()
			while obj is not None and id(obj) not in seen:
				seen.add(id(obj))
				try:
					if obj.role in (self._role("LINK"), self._role("BUTTON")):
						return obj
				except Exception:
					pass
				obj = self._parent(obj)
		# Segundo: UIA TextRange.GetChildren devolve os controlos incorporados
		# na linha, incluindo links que nao estao no inicio/fim do paragrafo.
		# Nao ha DFS da cronologia nem pesquisa global da arvore.
		try:
			text_range = getattr(cursor, "_rangeObj", None)
			embedded = list(text_range.GetChildren()) if text_range is not None else []
		except Exception:
			embedded = []
		for element in embedded:
			try:
				obj = UIAHandler.handler.clientObject(element)
			except Exception:
				obj = None
			if obj is None:
				continue
			try:
				if obj.role in (self._role("LINK"), self._role("BUTTON")):
					return obj
			except Exception:
				pass
		return None

	def _activate_timeline_object(self, obj, gesture):
		"""Foca o controlo encontrado e envia Enter nativo."""
		if obj is None:
			return False
		try:
			if not self._setRealFocus(obj):
				return False
			gesture.send()
			return True
		except Exception:
			return False

	def script_readFull(self, gesture):
		"""Lê o texto completo ou abre a sessão seleccionada."""
		if self._session_switcher_active:
			self._open_selected_session_from_switcher(gesture)
			return
		if not self._navigationActive:
			gesture.send()
			return
		if not self._api_active and self._textCursor is not None:
			if self._inlineCurrent is not None:
				self._toggle_inline_button(self._inlineCurrent)
				return
			actionable = self._actionable_from_cursor()
			if actionable is not None and self._activate_timeline_object(actionable, gesture):
				return
		elif not self._api_active and self._textCursor is None:
			if self._items and self._index is not None and 0 <= self._index < len(self._items):
				entry = self._items[self._index]
				if entry.get("role") in (self._role("BUTTON"), self._role("LINK")):
					if self._activate_timeline_object(entry.get("obj"), gesture):
						return
		label = "OpenCode"
		if self._api_active:
			if not self._api_items or not (0 <= self._api_index < len(self._api_items)):
				ui.message("Este item não tem texto.")
				return
			item = self._api_items[self._api_index]
			text = item.get("detail") or item.get("text") or ""
			label = item.get("label") or label
		elif self._textCursor is not None:
			text = self._text_line_from_cursor(self._textCursor)
		else:
			if not self._items or self._index is None or not (0 <= self._index < len(self._items)):
				ui.message("Este item não tem texto.")
				return
			text = self._items[self._index].get("text", "")
		if not text:
			ui.message("Este item não tem texto.")
			return
		if len(text) > 400:
			ui.browseableMessage(text, title=label)
		else:
			ui.message(text)

	def script_copyItem(self, gesture):
		"""Copia o item atual, ou a última resposta, para a área de transferência."""
		if self._navigationActive:
			label = ""
			if self._api_active:
				if not self._api_items or not (0 <= self._api_index < len(self._api_items)):
					ui.message("Nada para copiar.")
					return
				item = self._api_items[self._api_index]
				text = item.get("detail") or item.get("text") or ""
				label = item.get("label", "")
			elif self._textCursor is not None:
				if self._inlineCurrent is not None:
					text = self._button_display_name(self._inlineCurrent)
					label = _t("current_button")
				else:
					text = self._text_line_from_cursor(self._textCursor)
					label = "linha atual"
			else:
				if not self._items or self._index is None or not (0 <= self._index < len(self._items)):
					ui.message("Nada para copiar.")
					return
				text = self._items[self._index].get("text", "")
				label = "item atual"
			self._copy_text(text, label)
			return

		# Fora da navegação: copiar a última resposta do assistente via API.
		if not self.api.discover():
			ui.message("Servidor local do OpenCode não encontrado.")
			return
		session_id = self._resolve_session(announce=True)
		if not session_id:
			return
		messages = self.api.messages(session_id)
		items = build_items(messages)
		if not items:
			ui.message("Nada para copiar.")
			return
		target = len(items) - 1
		for position in range(len(items) - 1, -1, -1):
			if items[position]["kind"] == "resposta":
				target = position
				break
		item = items[target]
		self._copy_text(item.get("detail") or item.get("text") or "", item.get("label", ""))

	def _copy_text(self, text, label=""):
		if not text:
			ui.message("Nada para copiar.")
			return
		try:
			copied = api.copyToClip(text, notify=True)
		except Exception:
			copied = False
		if copied:
			ui.message("Copiado: %s" % (label or "texto"))
		else:
			ui.message("Não foi possível copiar para a área de transferência.")

	# -- extras pela API local ----------------------------------------------

	def script_reportStatus(self, gesture):
		"""Apresenta o estado da sessão: modelo, atividade e custos."""
		if not self.api.discover():
			ui.message("Servidor local do OpenCode não encontrado.")
			return
		session_id = self._resolve_session(announce=True)
		if not session_id:
			return
		session = self.api.session(session_id) or {}
		active = self.api.active()
		busy = session_id in (active or {})
		messages = self.api.messages(session_id)
		permissions = self.api.permissions(session_id)
		tokens = session.get("tokens") or {}
		model = session.get("model") or {}
		parts = []
		parts.append("Sessão %s" % (session.get("title") or session_id))
		parts.append(
			"Agente %s, modelo %s do %s" % (
				session.get("agent") or "build",
				model.get("id") or "desconhecido",
				model.get("providerID") or "desconhecido",
			)
		)
		parts.append("Estado: %s" % ("a trabalhar" if busy else "em espera"))
		if messages:
			parts.append("%d mensagens na conversa" % len(messages))
		if tokens.get("input") or tokens.get("output"):
			parts.append(
				"Tokens: %s de entrada, %s de saída, %s de raciocínio" % (
					format_tokens(tokens.get("input")),
					format_tokens(tokens.get("output")),
					format_tokens(tokens.get("reasoning")),
				)
			)
		parts.append("Custo %s" % format_cost(session.get("cost")))
		version = self.api.version or "desconhecida"
		parts.append("OpenCode %s" % version)
		if permissions:
			parts.append("%d pedidos de permissão pendentes" % len(permissions))
		if self._pending_new > 0:
			parts.append("%d itens novos desde a última posição de leitura" % self._pending_new)
		ui.message(". ".join(parts) + ".")

	def script_sendPrompt(self, gesture):
		"""Escreve e envia uma mensagem para a sessão atual."""
		import gui
		if not self.api.discover():
			ui.message("Servidor local do OpenCode não encontrado.")
			return
		session_id = self._resolve_session(announce=True)
		if not session_id:
			return
		session = self.api.session(session_id) or {}
		title = session.get("title") or session_id
		try:
			text = _prompt_dialog(gui.mainFrame, title)
		except Exception:
			ui.message("Não foi possível abrir a caixa de escrita.")
			return
		if not text:
			return
		result = self.api.send_prompt(session_id, text)
		if result is None:
			ui.message("Não foi possível enviar a mensagem. Tenta novamente.")
			return
		ui.message("Mensagem enviada. A acompanhar a resposta.")
		self._deactivate_api()
		self._resetHistory()
		self._api_active = True
		self._navigationActive = True
		self._api_fingerprint = None
		self._last_updated = None
		loaded = self._load_items(announce_errors=False)
		if loaded and self._api_items:
			self._api_index = len(self._api_items) - 1
		self._start_polling()

	def _start_session_search(self, session_id, title):
		"""Abre o pesquisador nativo do OpenCode para localizar a sessão."""
		search = self._find_by_automation_id("search")
		if search is None:
			ui.message("Não encontrei a pesquisa nativa de sessões do OpenCode.")
			return
		try:
			self._focus_object(search)
			search.doAction()
		except Exception:
			ui.message("Não foi possível abrir a pesquisa nativa de sessões.")
			return
		core.callLater(350, self._type_session_search, session_id, title)

	def _type_session_search(self, session_id, title):
		"""Pesquisa o título no selector nativo; a API de pesquisa é global."""
		search_input = self._find_by_automation_id("switcher-input")
		if search_input is None:
			ui.message("A pesquisa do OpenCode não apresentou o campo de texto.")
			return
		try:
			self._focus_object(search_input)
			api.copyToClip(title, notify=False)
			import keyboardHandler
			keyboardHandler.KeyboardInputGesture.fromName("control+v").send()
		except Exception as error:
			ui.message("Não foi possível pesquisar a sessão: %s." % error)
			return
		core.callLater(900, self._activate_session_search_result, session_id, title)

	def _activate_session_search_result(self, session_id, title):
		"""Activa a linha exacta devolvida pela pesquisa nativa do OpenCode."""
		result = self._find_by_automation_id("palette-row-session:%s" % session_id)
		if result is None:
			ui.message("A pesquisa do OpenCode não devolveu a sessão escolhida. Não alterei a sessão actual.")
			return
		selected = self._select_uia_item(result)
		if not selected:
			try:
				self._focus_object(result)
				import keyboardHandler
				keyboardHandler.KeyboardInputGesture.fromName("enter").send()
			except Exception as error:
				ui.message("Não foi possível activar a sessão escolhida: %s." % error)
				return
		core.callLater(900, self._verify_session_activation, session_id, title)

	def _verify_session_activation(self, session_id, title):
		"""Só confirma a mudança depois de a árvore UIA mostrar a sessão pedida."""
		active_id = self._session_from_uia()
		if active_id != session_id:
			ui.message("O OpenCode não confirmou a abertura da sessão %s. Mantive a identificação da sessão visível." % title)
			self._session_id = active_id
			return
		self._session_id = session_id
		ui.message("Sessão %s aberta e confirmada." % title)

	def _collect_native_session_results(self):
		"""Recolhe os resultados da paleta pela ordem apresentada na UIA."""
		try:
			root = api.getForegroundObject()
		except Exception:
			root = None
		if root is None:
			return []
		queue = [root]
		seen = set()
		results = []
		while queue and len(seen) < 2500:
			obj = queue.pop(0)
			if obj is None or id(obj) in seen:
				continue
			seen.add(id(obj))
			try:
				aid = getattr(obj, "UIAAutomationId", "") or ""
				if aid.startswith("palette-row-session:"):
					session_id = aid.split(":", 1)[1]
					name = (getattr(obj, "name", "") or "").strip()
					if session_id and name:
						results.append((obj, session_id, name))
			except Exception:
				pass
			try:
				queue.extend(obj.children)
			except Exception:
				pass
		return results

	def _focus_native_session_switcher(self):
		"""Entrega o foco ao campo e activa setas próprias para os resultados."""
		search_input = self._find_by_automation_id("switcher-input")
		if search_input is None:
			ui.message("A pesquisa nativa abriu, mas não encontrei o campo de pesquisa.")
			return
		if not self._focus_object(search_input):
			ui.message("Não foi possível focar a pesquisa nativa de sessões.")
			return
		self._session_switcher_results = self._collect_native_session_results()
		self._session_switcher_index = -1
		self._session_switcher_active = True
		ui.message(
			"Pesquisa de sessões aberta. Usa as setas cima e baixo para percorrer "
			"os resultados e Enter para abrir a sessão. Tab continua disponível."
		)

	def _move_session_switcher(self, direction):
		"""Percorre explicitamente os resultados nativos, sem depender do Tab."""
		results = self._collect_native_session_results()
		if results:
			self._session_switcher_results = results
		if not self._session_switcher_results:
			ui.message("Não há resultados de sessões visíveis. Escreve para pesquisar.")
			return
		index = self._session_switcher_index + direction
		index = max(0, min(index, len(self._session_switcher_results) - 1))
		self._session_switcher_index = index
		obj, session_id, name = self._session_switcher_results[index]
		if not self._focus_object(obj):
			ui.message("Não foi possível focar o resultado.")
			return
		ui.message("%s. %d de %d." % (name, index + 1, len(self._session_switcher_results)))

	def _open_selected_session_from_switcher(self, gesture):
		"""Activa por Enter o resultado actualmente percorrido com as setas."""
		results = self._collect_native_session_results()
		if results:
			self._session_switcher_results = results
		if not (0 <= self._session_switcher_index < len(self._session_switcher_results)):
			# Se ainda não foi percorrido nenhum resultado, deixar o Enter
			# nativo actuar sobre a selecção actual do OpenCode.
			self._session_switcher_active = False
			gesture.send()
			return
		obj, session_id, title = self._session_switcher_results[self._session_switcher_index]
		self._session_switcher_active = False
		self._session_switcher_results = []
		self._session_switcher_index = -1
		try:
			self._focus_object(obj)
			gesture.send()
		except Exception:
			if not self._select_uia_item(obj):
				ui.message("Não foi possível activar a sessão seleccionada.")
				return
		core.callLater(900, self._verify_session_activation, session_id, title)

	def script_sessionList(self, gesture):
		"""Abre o selector nativo, acessível, de sessões do OpenCode."""
		# A lista wx anterior não expunha os itens à UIA e o NVDA anunciava
		# «Este item não tem texto». A paleta nativa expõe resultados com nome
		# e AutomationId; as setas percorrem esses resultados explicitamente.
		self._deactivate_all()
		search = self._find_by_automation_id("search")
		if search is None:
			# Versões sem a paleta nativa (ou ambientes que não a expõem)
			# mantêm o selector acessível alimentado pela API local.
			self._legacy_session_list()
			return
		try:
			self._focus_object(search)
			search.doAction()
		except Exception:
			self._legacy_session_list()
			return
		core.callLater(350, self._focus_native_session_switcher)

	def _legacy_session_list(self):
		"""Selector de sessões de recurso quando a paleta nativa não existe."""
		sessions = []
		try:
			if not self.api.discover():
				ui.message("Servidor local do OpenCode não encontrado.")
				return
			sessions = self.api.sessions()
		except Exception:
			ui.message("Não foi possível contactar o servidor local do OpenCode.")
			return
		rows = []
		for session in sessions or []:
			session_id = session.get("id")
			if not session_id:
				continue
			title = str(session.get("title") or "(sem título)")
			stamp = format_time((session.get("time") or {}).get("updated"))
			label = "%s - %s" % (title, stamp) if stamp else title
			rows.append((label, session_id, title))
		if not rows:
			ui.message("Não foram encontradas sessões.")
			return
		try:
			import gui
			chosen = _choice_dialog(
				gui.mainFrame,
				"Sessões do OpenCode",
				"Escolhe uma sessão. Usa as setas e prime Enter para abrir:",
				[(label, session_id) for label, session_id, _title in rows],
			)
		except Exception:
			ui.message("Não foi possível abrir a lista de sessões.")
			return
		if not chosen:
			return
		selected = next((entry for entry in rows if entry[1] == chosen), None)
		if selected is None:
			ui.message("A sessão escolhida já não consta da lista. Não alterei a sessão atual.")
			return
		self._deactivate_all()
		title = selected[2]
		tab = self._find_by_automation_id("t-ses_%s" % chosen)
		if tab is not None:
			try:
				selected_tab = self._select_uia_item(tab)
			except Exception:
				selected_tab = False
			if not selected_tab:
				try:
					self._focus_object(tab)
				except Exception:
					pass
			self._session_id = chosen
			ui.message(_t("session_focused", title=title))
			return
		self._start_session_search(chosen, title)

	def _load_sessions_background(self):
		"""Executa descoberta HTTP e paginação fora da thread principal."""
		sessions = []
		error = None
		try:
			if not self.api.discover():
				error = "Servidor local do OpenCode não encontrado."
			else:
				sessions = self.api.sessions()
		except Exception:
			error = traceback.format_exc()
		self._dispatch_to_ui(self._show_session_list, sessions, error)

	def _show_session_list(self, sessions, error):
		"""Apresenta os resultados no ciclo UI do NVDA."""
		import gui
		self._sessions_loading = False
		if error:
			if "\n" in error:
				try:
					folder = os.path.join(os.path.expanduser("~"), "Downloads", "opencode nvda")
					os.makedirs(folder, exist_ok=True)
					path = os.path.join(folder, "erro-lista-sessoes.txt")
					with open(path, "w", encoding="utf-8") as stream:
						stream.write(error)
				except Exception:
					pass
			ui.message(error if "\n" not in error else "Ocorreu um erro ao carregar as sessões. Consulte erro-lista-sessoes.txt em Downloads, na pasta opencode nvda.")
			return
		rows = []
		for session in sessions or []:
			session_id = session.get("id")
			if not session_id:
				continue
			title = str(session.get("title") or "(sem título)")
			stamp = format_time((session.get("time") or {}).get("updated"))
			label = "%s — %s" % (title, stamp) if stamp else title
			rows.append((label, session_id, title))
		if not rows:
			ui.message("Não foram encontradas sessões.")
			return
		try:
			chosen = _choice_dialog(
				gui.mainFrame,
				"Sessões do OpenCode",
				"Escolhe uma sessão. Usa as setas e prime Enter para abrir:",
				[(label, session_id) for label, session_id, _title in rows],
			)
		except Exception:
			try:
				folder = os.path.join(os.path.expanduser("~"), "Downloads", "opencode nvda")
				os.makedirs(folder, exist_ok=True)
				path = os.path.join(folder, "erro-lista-sessoes.txt")
				with open(path, "w", encoding="utf-8") as stream:
					stream.write(traceback.format_exc())
			except Exception:
				pass
			ui.message("Não foi possível abrir a lista de sessões. O erro técnico foi guardado em Downloads, na pasta opencode nvda.")
			return
		if not chosen:
			return
		selected = next((entry for entry in rows if entry[1] == chosen), None)
		if selected is None:
			ui.message("A sessão escolhida já não consta da lista. Não alterei a sessão actual.")
			return
		self._deactivate_all()
		title = selected[2]
		tab = self._find_by_automation_id("t-ses_%s" % chosen)
		if tab is not None:
			# TabItem expõe SelectionItemPattern; doAction() pode apenas focar
			# o elemento sem mudar a sessão apresentada.
			selected_tab = self._select_uia_item(tab)
			if not selected_tab:
				try:
					self._focus_object(tab)
					import keyboardHandler
					keyboardHandler.KeyboardInputGesture.fromName("enter").send()
				except Exception:
					ui.message("Não foi possível activar o separador escolhido.")
					return
			core.callLater(900, self._verify_session_activation, chosen, title)
			return
		self._start_session_search(chosen, title)

	# -- diagnóstico --------------------------------------------------------

	def script_diagnoseTimeline(self, gesture):
		"""Cria um ficheiro com evidências da cronologia UIA e da API."""
		folder = os.path.join(os.path.expanduser("~"), "Downloads", "opencode nvda")
		path = os.path.join(folder, "diagnostico.txt")
		try:
			os.makedirs(folder, exist_ok=True)
			lines = []
			lines.append("OpenCode NVDA %s - diagnóstico" % ADDON_VERSION)
			lines.append("Aplicação em primeiro plano: %r" % self._app_is_foreground())
			lines.append(
				"Navegação ativa: %r | modo API: %r | API a carregar: %r" % (
					self._navigationActive, self._api_active, self._timeline_loading
				)
			)
			lines.append("Cursor TextInfo ativo: %r" % (self._textCursor is not None))
			if self._textCursor is not None:
				lines.append(
					"Linha TextInfo atual: %r" % short_text(
						self._text_line_from_cursor(self._textCursor), 240
					)
				)

			focus = api.getFocusObject()
			focus_info = []
			try:
				current = focus
				seen = set()
				while current is not None and id(current) not in seen and len(focus_info) < 12:
					seen.add(id(current))
					focus_info.append("%r/%r/%r" % (
						getattr(current, "name", ""),
						getattr(current, "role", None),
						getattr(current, "UIAAutomationId", None),
					))
					current = self._parent(current)
			except Exception:
				focus_info = ["indisponível"]
			lines.append("Ancestrais do foco: %s" % " <- ".join(focus_info))

			timeline = self._locateTimeline()
			lines.append("Cronologia UIA encontrada: %r" % (timeline is not None))
			if timeline is not None:
				try:
					lines.append("Contentor de deslocamento: %r" % (
						getattr(self._scrollContainer, "UIAAutomationId", None)
					))
				except Exception:
					lines.append("Contentor de deslocamento: indisponível")
				lines.append("Posição vertical: %r" % self._scrollPercent())
				try:
					snapshot = self._collectSnapshotGroups()
				except Exception as error:
					snapshot = []
					lines.append("Erro no instantâneo UIA: %r" % (error,))
				flat = [entry for group in snapshot for entry in group["entries"]]
				lines.append("Grupos visíveis: %d" % len(snapshot))
				for group in snapshot:
					lines.append("GRUPO %r | elementos=%d" % (
						group["key"], len(group["entries"])
					))
				lines.append("Elementos visíveis: %d" % len(flat))
				for i, entry in enumerate(flat[:500]):
					lines.append("%03d | %r | papel=%r | id=%r | focável=%r | grupo=%r" % (
						i + 1, entry["text"], entry["role"], entry["aid"],
						entry["focusable"], entry["key"][0],
					))
				try:
					copy_button = self._latestCopyButton()
				except Exception:
					copy_button = None
				lines.append("Botão Copiar resposta encontrado: %r" % (copy_button is not None))
				if copy_button is not None:
					lines.append("Botão Copiar resposta: nome=%r | id=%r | focável=%r" % (
						getattr(copy_button, "name", ""),
						getattr(copy_button, "UIAAutomationId", ""),
						getattr(copy_button, "isFocusable", False),
					))
			else:
				lines.append("Contentor de deslocamento: None")
				lines.append("Posição vertical: None")
				lines.append("Grupos visíveis: 0")
				lines.append("Elementos visíveis: 0")

			lines.append("Elementos UIA acumulados: %d | índice: %r" % (
				len(self._items), self._index
			))
			lines.append("Índice selecionado UIA: %r" % (self._selectedKey,))

			discovered = self.api.discover()
			lines.append("Servidor API encontrado: %r" % discovered)
			if discovered:
				lines.append("URL: %r" % self.api.base)
				lines.append("Versão do OpenCode: %r" % self.api.version)
			lines.append("Sessão detetada na interface: %r" % self._session_from_uia())
			session_id = self._resolve_session(announce=False)
			lines.append("Sessão usada: %r" % session_id)
			if discovered and session_id:
				messages = self.api.messages(session_id)
				items = build_items(messages)
				lines.append("Mensagens API: %d | itens API: %d" % (
					len(messages), len(items)
				))
				lines.append("Impressão digital: %r" % fingerprint(messages))
				try:
					permissions = self.api.permissions(session_id)
					lines.append("Permissões pendentes: %d" % len(permissions))
				except Exception:
					pass
			lines.append("Modo API ativo: %r | índice API: %r | itens API em memória: %d" % (
				self._api_active, self._api_index, len(self._api_items)
			))
			lines.append("Itens novos pendentes: %d" % self._pending_new)

			with open(path, "w", encoding="utf-8") as stream:
				stream.write("\n".join(lines) + "\n")
		except Exception:
			try:
				with open(path, "a", encoding="utf-8") as stream:
					stream.write("\nERRO\n" + traceback.format_exc())
			except Exception:
				pass
			ui.message("Erro ao guardar o diagnóstico.")
			return
		ui.message("Diagnóstico guardado em Transferências, opencode nvda.")

	def script_diagnose(self, gesture):
		"""Alias do diagnóstico da cronologia."""
		self.script_diagnoseTimeline(gesture)

	# -- manutenção ---------------------------------------------------------

	def terminate(self):
		self._deactivate_all()
		try:
			super(AppModule, self).terminate()
		except Exception:
			pass

	# Descrições dos gestos (usadas no diálogo de gestos do NVDA).
	script_timelineStart.__doc__ = "Entra na cronologia acessível do OpenCode"
	script_timelineEnd.__doc__ = "Vai para a resposta mais recente"
	script_focusPrompt.__doc__ = "Foca o campo de escrita do OpenCode"
	script_sendPrompt.__doc__ = "Escreve e envia uma mensagem para o OpenCode"
	script_reportStatus.__doc__ = "Apresenta o estado da sessão atual"
	script_sessionList.__doc__ = "Lista as sessões recentes"
	script_copyItem.__doc__ = "Copia o item atual ou a última resposta"
	script_readFull.__doc__ = "Lê o texto completo do item ou da linha atual"
	script_readDetail.__doc__ = "Lê os detalhes do item atual"
	script_firstItem.__doc__ = "Vai para o primeiro item da cronologia"
	script_lastItem.__doc__ = "Vai para o último item da cronologia"
	script_exitTimeline.__doc__ = "Termina a navegação na cronologia"
	script_timelineNext.__doc__ = "Avança para a linha ou item seguinte da cronologia"
	script_timelinePrevious.__doc__ = "Recua para a linha ou item anterior da cronologia"
	script_timelineSpace.__doc__ = "Expande a atividade atual ou lê os detalhes do item"
	script_diagnoseTimeline.__doc__ = "Cria um ficheiro de diagnóstico UIA e API"
	script_diagnose.__doc__ = "Cria um ficheiro de diagnóstico UIA e API"
