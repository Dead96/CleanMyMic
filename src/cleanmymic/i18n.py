"""Interface languages: English, Italian, German, French, Spanish.

The default is the Windows display language (English if it is not one of the five); the user can pick another one, or go back to
"System default", from the tray menu (`Settings.language`: "" = system, otherwise a code from `LANGUAGES`).
Only what the user sees is translated: menu, status, warnings, balloons and dialogs. Logs, the command line and docs stay English.

`t(key, **values)` looks the key up in the current language, falls back to English, and finally returns the key itself.
Strings with `{placeholders}` are filled with `str.format`, so a placeholder must appear in every language (a test checks it).
"""

from __future__ import annotations

import os
import sys

LANGUAGES = {"en": "English", "it": "Italiano", "de": "Deutsch", "fr": "Français", "es": "Español"}
_ORDER = tuple(LANGUAGES)  # the order of the columns in STRINGS below

_WINDOWS_PRIMARY_LANGUAGE = {0x09: "en", 0x10: "it", 0x07: "de", 0x0C: "fr", 0x0A: "es"}

_current = "en"


def system_language() -> str:
    """The Windows display language if it is one of ours, else English."""
    primary = None
    if sys.platform == "win32":
        try:
            import ctypes

            primary = ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF
        except (AttributeError, OSError):
            primary = None
    if primary in _WINDOWS_PRIMARY_LANGUAGE:
        return _WINDOWS_PRIMARY_LANGUAGE[primary]
    code = (os.environ.get("LC_ALL") or os.environ.get("LANG") or "")[:2].lower()
    return code if code in LANGUAGES else "en"


def resolve(setting: str = "") -> str:
    """Language code for a `Settings.language` value: an explicit choice wins, then $CLEANMYMIC_LANG (testing), then the system."""
    if setting in LANGUAGES:
        return setting
    forced = os.environ.get("CLEANMYMIC_LANG", "")
    return forced if forced in LANGUAGES else system_language()


def set_language(code: str) -> str:
    global _current
    _current = code if code in LANGUAGES else "en"
    return _current


def get_language() -> str:
    return _current


def t(key: str, **values) -> str:
    row = STRINGS.get(key)
    if row is None:
        return key
    text = row.get(_current) or row["en"]
    return text.format(**values) if values else text


def _s(*texts: str) -> dict[str, str]:
    assert len(texts) == len(_ORDER)
    return dict(zip(_ORDER, texts, strict=True))


_CABLE_TAIL = (
    "call apps set to 'Default' would send the other participants' voices into your microphone (echo). "
    "Set it to your headphones in Sound settings."
)

# key: (en, it, de, fr, es)
STRINGS: dict[str, dict[str, str]] = {
    # ---- tray menu ----
    "menu.status": _s("Status: {summary}", "Stato: {summary}", "Status: {summary}", "État : {summary}", "Estado: {summary}"),
    "menu.warning": _s("Warning: {text}", "Attenzione: {text}", "Warnung: {text}", "Attention : {text}", "Aviso: {text}"),
    "menu.noise": _s("Noise cancellation", "Cancellazione del rumore", "Geräuschunterdrückung", "Suppression du bruit",
                     "Cancelación de ruido"),
    "menu.microphone": _s("Microphone", "Microfono", "Mikrofon", "Microphone", "Micrófono"),
    "menu.no_mic": _s("(no microphone found)", "(nessun microfono trovato)", "(kein Mikrofon gefunden)",
                      "(aucun microphone trouvé)", "(no se encontró ningún micrófono)"),
    "menu.monitor": _s("Hear myself in headphones", "Ascolta la mia voce in cuffia",
                       "Mich selbst im Kopfhörer hören", "M'entendre dans le casque",
                       "Escucharme en los auriculares"),
    "menu.gate": _s("Filter other voices", "Filtra le altre voci", "Andere Stimmen filtern", "Filtrer les autres voix",
                    "Filtrar otras voces"),
    "menu.gate_na": _s("Filter other voices (not available)", "Filtra le altre voci (non disponibile)",
                       "Andere Stimmen filtern (nicht verfügbar)", "Filtrer les autres voix (indisponible)",
                       "Filtrar otras voces (no disponible)"),
    "menu.record": _s("Record my voice...", "Registra la mia voce...", "Meine Stimme aufnehmen...",
                      "Enregistrer ma voix...", "Grabar mi voz..."),
    "menu.record_again": _s("Record my voice again...", "Registra di nuovo la mia voce...", "Meine Stimme erneut aufnehmen...",
                            "Réenregistrer ma voix...", "Volver a grabar mi voz..."),
    "menu.recording": _s("Recording your voice... {pct}% (show window)", "Registrazione della voce... {pct}% (mostra finestra)",
                         "Stimme wird aufgenommen... {pct} % (Fenster zeigen)",
                         "Enregistrement de la voix... {pct} % (afficher la fenêtre)",
                         "Grabando la voz... {pct} % (mostrar ventana)"),
    "menu.delete_voiceprint": _s("Delete my voiceprint", "Elimina la mia impronta vocale", "Meinen Stimmabdruck löschen",
                                 "Supprimer mon empreinte vocale", "Eliminar mi huella de voz"),
    "menu.rec_start": _s("Record test audio...", "Registra audio di prova...", "Testaufnahme starten...",
                         "Enregistrer un audio de test...", "Grabar audio de prueba..."),
    "menu.rec_stop": _s("Stop test recording ({time})", "Ferma la registrazione di prova ({time})",
                        "Testaufnahme beenden ({time})", "Arrêter l'enregistrement de test ({time})",
                        "Detener la grabación de prueba ({time})"),
    "menu.rec_delete": _s("Delete test recordings", "Elimina le registrazioni di prova", "Testaufnahmen löschen",
                          "Supprimer les enregistrements de test", "Eliminar las grabaciones de prueba"),
    "menu.autostart": _s("Start with Windows", "Avvia con Windows", "Mit Windows starten", "Démarrer avec Windows",
                         "Iniciar con Windows"),
    "menu.restart": _s("Restart audio engine", "Riavvia il motore audio", "Audio-Engine neu starten",
                       "Redémarrer le moteur audio", "Reiniciar el motor de audio"),
    "menu.folder": _s("Open settings/log folder", "Apri la cartella di impostazioni e log",
                      "Einstellungs-/Protokollordner öffnen", "Ouvrir le dossier des réglages et du journal",
                      "Abrir la carpeta de ajustes y registro"),
    "menu.quit": _s("Quit", "Esci", "Beenden", "Quitter", "Salir"),
    "menu.language": _s("Language", "Lingua", "Sprache", "Langue", "Idioma"),
    "menu.language_system": _s("System default", "Predefinita di sistema", "Systemstandard", "Langue du système",
                               "Predeterminado del sistema"),
    # ---- tooltip, balloons ----
    "tray.tip_warning": _s(" (see warning)", " (vedi avviso)", " (siehe Warnung)", " (voir l'avertissement)", " (ver aviso)"),
    "tray.hotkey_busy": _s("Hotkey {hotkey} is already in use; use the tray menu.",
                           "La scorciatoia {hotkey} è già usata da un altro programma: usa il menu della tray.",
                           "Die Tastenkombination {hotkey} wird bereits verwendet; nutze das Tray-Menü.",
                           "Le raccourci {hotkey} est déjà utilisé ; utilisez le menu de la zone de notification.",
                           "El atajo {hotkey} ya está en uso; usa el menú de la bandeja."),
    # ---- status line ----
    "status.on": _s("ON ({mode})", "ATTIVO ({mode})", "AN ({mode})", "ACTIVÉ ({mode})", "ACTIVADO ({mode})"),
    "status.off": _s("OFF (bypass)", "SPENTO (bypass)", "AUS (Bypass)", "DÉSACTIVÉ (bypass)", "DESACTIVADO (bypass)"),
    "status.idle": _s("IDLE: microphone free, waiting for an app to use CABLE Output",
                      "IN ATTESA: microfono libero, nessuna app usa CABLE Output",
                      "BEREIT: Mikrofon frei, keine App nutzt CABLE Output",
                      "EN VEILLE : microphone libre, aucune application n'utilise CABLE Output",
                      "EN ESPERA: micrófono libre, ninguna aplicación usa CABLE Output"),
    "status.error": _s("ERROR: {error}", "ERRORE: {error}", "FEHLER: {error}", "ERREUR : {error}", "ERROR: {error}"),
    "mode.rnnoise": _s("RNNoise (light)", "RNNoise (leggero)", "RNNoise (leicht)", "RNNoise (léger)", "RNNoise (ligero)"),
    "error.no_mic": _s("no microphone found", "nessun microfono trovato", "kein Mikrofon gefunden",
                       "aucun microphone trouvé", "no se encontró ningún micrófono"),
    "error.stalled": _s("microphone not delivering audio", "il microfono non fornisce audio", "Mikrofon liefert kein Audio",
                        "le microphone ne fournit pas d'audio", "el micrófono no entrega audio"),
    # ---- warnings ----
    "warn.cable_playback": _s(
        "Windows' default playback device is CABLE Input: " + _CABLE_TAIL,
        "Il dispositivo di riproduzione predefinito di Windows è CABLE Input: le app di chiamata impostate su «Predefinito» "
        "manderebbero nel tuo microfono le voci degli altri partecipanti (eco). Impostalo sulle tue cuffie nelle impostazioni audio.",
        "Das Standard-Wiedergabegerät von Windows ist CABLE Input: Anruf-Apps, die auf „Standard“ stehen, würden die Stimmen "
        "der anderen Teilnehmer in dein Mikrofon senden (Echo). Stelle in den Soundeinstellungen deinen Kopfhörer ein.",
        "Le périphérique de lecture par défaut de Windows est CABLE Input : les applications d'appel réglées sur « Par défaut » "
        "enverraient la voix des autres participants dans votre microphone (écho). Choisissez votre casque dans les paramètres de son.",
        "El dispositivo de reproducción predeterminado de Windows es CABLE Input: las aplicaciones de llamada configuradas en "
        "«Predeterminado» enviarían las voces de los demás participantes a tu micrófono (eco). Configúralo con tus auriculares "
        "en los ajustes de sonido."),
    "warn.cable_comms": _s(
        "Windows' default communications playback device is CABLE Input: " + _CABLE_TAIL,
        "Il dispositivo di riproduzione predefinito per le comunicazioni di Windows è CABLE Input: le app di chiamata impostate su "
        "«Predefinito» manderebbero nel tuo microfono le voci degli altri partecipanti (eco). Impostalo sulle tue cuffie nelle "
        "impostazioni audio.",
        "Das Standard-Kommunikationsgerät (Wiedergabe) von Windows ist CABLE Input: Anruf-Apps, die auf „Standard“ stehen, würden "
        "die Stimmen der anderen Teilnehmer in dein Mikrofon senden (Echo). Stelle in den Soundeinstellungen deinen Kopfhörer ein.",
        "Le périphérique de communication par défaut (lecture) de Windows est CABLE Input : les applications d'appel réglées sur "
        "« Par défaut » enverraient la voix des autres participants dans votre microphone (écho). Choisissez votre casque dans les "
        "paramètres de son.",
        "El dispositivo de comunicaciones predeterminado (reproducción) de Windows es CABLE Input: las aplicaciones de llamada "
        "configuradas en «Predeterminado» enviarían las voces de los demás participantes a tu micrófono (eco). Configúralo con "
        "tus auriculares en los ajustes de sonido."),
    "warn.silence": _s(
        "The microphone is delivering only silence: is it muted, or in use by another app? Trying to reopen it.",
        "Il microfono fornisce solo silenzio: è disattivato o usato da un'altra app? Provo a riaprirlo.",
        "Das Mikrofon liefert nur Stille: Ist es stummgeschaltet oder wird es von einer anderen App verwendet? "
        "Ich versuche, es neu zu öffnen.",
        "Le microphone ne fournit que du silence : est-il coupé ou utilisé par une autre application ? Tentative de réouverture.",
        "El micrófono solo entrega silencio: ¿está silenciado o lo usa otra aplicación? Intentando reabrirlo."),
    "warn.monitor_off": _s("Self-monitor off: {error}", "Ascolto in cuffia spento: {error}", "Selbsthören aus: {error}",
                           "Retour casque désactivé : {error}", "Retorno en auriculares desactivado: {error}"),
    "warn.gate_off": _s("Voice filter off: {reason}", "Filtro voci spento: {reason}", "Stimmenfilter aus: {reason}",
                        "Filtre de voix désactivé : {reason}", "Filtro de voces desactivado: {reason}"),
    "warn.gate_stopped": _s("Voice filter stopped: {error}", "Filtro voci fermato: {error}", "Stimmenfilter angehalten: {error}",
                            "Filtre de voix arrêté : {error}", "Filtro de voces detenido: {error}"),
    "menu.download_model": _s("Download the voice model (28 MB)...", "Scarica il modello vocale (28 MB)...",
                              "Sprachmodell herunterladen (28 MB)...", "Télécharger le modèle de voix (28 Mo)...",
                              "Descargar el modelo de voz (28 MB)..."),
    "menu.downloading": _s("Downloading the voice model... {pct}%", "Scaricamento del modello vocale... {pct}%",
                           "Sprachmodell wird geladen... {pct} %", "Téléchargement du modèle de voix... {pct} %",
                           "Descargando el modelo de voz... {pct} %"),
    "model.confirm_title": _s("CleanMyMic - voice model", "CleanMyMic - modello vocale", "CleanMyMic - Sprachmodell",
                              "CleanMyMic - modèle de voix", "CleanMyMic - modelo de voz"),
    "model.confirm": _s(
        "The voice filter needs a speaker-recognition model (about {size} MB) that is not included in the installer.\n\n"
        "It is downloaded once from {host} (WeSpeaker CAM++), checked against a fixed checksum and stored in:\n{folder}\n\n"
        "This is the only network access CleanMyMic makes, and only because you asked for it. Download it now?",
        "Il filtro delle voci richiede un modello di riconoscimento del parlante (circa {size} MB) che non è incluso "
        "nell'installer.\n\n"
        "Viene scaricato una sola volta da {host} (WeSpeaker CAM++), verificato con un checksum fisso e salvato in:\n{folder}\n\n"
        "È l'unico accesso alla rete che CleanMyMic fa, e solo perché lo chiedi tu. Scaricarlo ora?",
        "Der Stimmenfilter benötigt ein Sprechererkennungsmodell (etwa {size} MB), das nicht im Installer enthalten ist.\n\n"
        "Es wird einmalig von {host} heruntergeladen (WeSpeaker CAM++), mit einer festen Prüfsumme verifiziert und gespeichert "
        "in:\n{folder}\n\n"
        "Das ist der einzige Netzwerkzugriff von CleanMyMic, und nur auf deinen Wunsch. Jetzt herunterladen?",
        "Le filtre de voix a besoin d'un modèle de reconnaissance du locuteur (environ {size} Mo) qui n'est pas inclus dans "
        "l'installateur.\n\n"
        "Il est téléchargé une seule fois depuis {host} (WeSpeaker CAM++), vérifié par une somme de contrôle fixe et enregistré "
        "dans :\n{folder}\n\n"
        "C'est le seul accès réseau de CleanMyMic, et uniquement à votre demande. Le télécharger maintenant ?",
        "El filtro de voces necesita un modelo de reconocimiento de locutor (unos {size} MB) que no se incluye en el "
        "instalador.\n\n"
        "Se descarga una sola vez desde {host} (WeSpeaker CAM++), se comprueba con una suma de verificación fija y se guarda "
        "en:\n{folder}\n\n"
        "Es el único acceso a la red que hace CleanMyMic, y solo porque lo pides. ¿Descargarlo ahora?"),
    "model.done": _s("Voice model downloaded. Now record your voice from the menu.",
                     "Modello vocale scaricato. Ora registra la tua voce dal menu.",
                     "Sprachmodell heruntergeladen. Nimm jetzt im Menü deine Stimme auf.",
                     "Modèle de voix téléchargé. Enregistrez maintenant votre voix depuis le menu.",
                     "Modelo de voz descargado. Ahora graba tu voz desde el menú."),
    "model.failed": _s("Download failed: {error}", "Scaricamento non riuscito: {error}",
                       "Download fehlgeschlagen: {error}", "Échec du téléchargement : {error}", "Error de descarga: {error}"),
    "gate.reason.onnx": _s("needs onnxruntime (uv sync --extra phase2)", "richiede onnxruntime (uv sync --extra phase2)",
                           "benötigt onnxruntime (uv sync --extra phase2)", "nécessite onnxruntime (uv sync --extra phase2)",
                           "requiere onnxruntime (uv sync --extra phase2)"),
    "gate.reason.model": _s("speaker model file not found (see docs/results.md, Phase 2)",
                            "file del modello vocale non trovato (vedi docs/results.md, Fase 2)",
                            "Sprechermodell-Datei nicht gefunden (siehe docs/results.md, Phase 2)",
                            "fichier du modèle de locuteur introuvable (voir docs/results.md, phase 2)",
                            "no se encuentra el archivo del modelo de voz (ver docs/results.md, fase 2)"),
    "gate.reason.voiceprint": _s("no voiceprint yet: record your voice first",
                                 "nessuna impronta vocale: registra prima la tua voce",
                                 "noch kein Stimmabdruck: nimm zuerst deine Stimme auf",
                                 "pas encore d'empreinte vocale : enregistrez d'abord votre voix",
                                 "aún no hay huella de voz: graba primero tu voz"),
    # ---- voice recording ----
    "enrol.progress": _s("Recording... {pct}%", "Registrazione... {pct}%", "Aufnahme läuft... {pct} %",
                         "Enregistrement... {pct} %", "Grabando... {pct} %"),
    "dlg.cancel": _s("Cancel", "Annulla", "Abbrechen", "Annuler", "Cancelar"),
    "dlg.close": _s("Close", "Chiudi", "Schließen", "Fermer", "Cerrar"),
    "tray.recording_tip": _s("Recording your voice: {pct}%", "Registrazione della voce: {pct}%",
                             "Stimme wird aufgenommen: {pct} %", "Enregistrement de la voix : {pct} %",
                             "Grabando la voz: {pct} %"),
    "tray.rec_tip": _s("Recording test audio: {time}", "Registrazione audio di prova: {time}",
                       "Testaufnahme läuft: {time}", "Enregistrement de test : {time}", "Grabando audio de prueba: {time}"),
    "rec.confirm_title": _s("Record test audio", "Registra audio di prova", "Testaufnahme", "Enregistrement de test",
                            "Grabación de prueba"),
    "rec.confirm": _s(
        "This saves, on this PC only, what your microphone hears: the raw sound and the processed sound, plus a log of "
        "what the voice filter decided. Anyone speaking near you is recorded too, so ask them first.\n\n"
        "It stops by itself after {minutes} minutes, or when you stop it from the menu. Nothing is sent anywhere. "
        "The files go in:\n{folder}\n\nStart recording?",
        "Salva, solo su questo PC, ciò che sente il microfono: il suono grezzo e quello elaborato, più un registro di ciò "
        "che ha deciso il filtro delle voci. Chi parla vicino a te viene registrato a sua volta: chiedi prima il suo "
        "consenso.\n\nSi ferma da sola dopo {minutes} minuti, o quando la fermi dal menu. Non viene inviato nulla "
        "da nessuna parte. I file vanno in:\n{folder}\n\nAvviare la registrazione?",
        "Speichert nur auf diesem PC, was Ihr Mikrofon hört: den Rohton und den verarbeiteten Ton sowie ein Protokoll der "
        "Entscheidungen des Stimmfilters. Wer neben Ihnen spricht, wird ebenfalls aufgenommen; fragen Sie vorher um "
        "Erlaubnis.\n\nDie Aufnahme endet von selbst nach {minutes} Minuten oder wenn Sie sie im Menü beenden. Es wird "
        "nichts versendet. Die Dateien liegen in:\n{folder}\n\nAufnahme starten?",
        "Enregistre, sur ce PC uniquement, ce que le microphone entend : le son brut et le son traité, plus un journal "
        "des décisions du filtre de voix. Les personnes qui parlent près de vous sont enregistrées aussi : demandez-leur "
        "d'abord.\n\nL'enregistrement s'arrête seul après {minutes} minutes, ou quand vous l'arrêtez depuis le menu. "
        "Rien n'est envoyé. Les fichiers vont dans :\n{folder}\n\nDémarrer l'enregistrement ?",
        "Guarda, solo en este PC, lo que oye el micrófono: el sonido sin procesar y el procesado, más un registro de lo "
        "que decidió el filtro de voces. Quien hable cerca de ti también queda grabado: pídele permiso antes.\n\n"
        "Se detiene sola tras {minutes} minutos, o cuando la detengas desde el menú. No se envía nada a ningún sitio. "
        "Los archivos van a:\n{folder}\n\n¿Iniciar la grabación?"),
    "rec.saved": _s("Test recording saved in {folder}", "Registrazione di prova salvata in {folder}",
                    "Testaufnahme gespeichert in {folder}", "Enregistrement de test sauvegardé dans {folder}",
                    "Grabación de prueba guardada en {folder}"),
    "rec.no_mic": _s("Cannot record: the microphone is not available.", "Impossibile registrare: il microfono non è disponibile.",
                     "Aufnahme nicht möglich: Das Mikrofon ist nicht verfügbar.",
                     "Enregistrement impossible : le microphone n'est pas disponible.",
                     "No se puede grabar: el micrófono no está disponible."),
    "rec.failed": _s("Cannot record: {error}", "Impossibile registrare: {error}", "Aufnahme nicht möglich: {error}",
                     "Enregistrement impossible : {error}", "No se puede grabar: {error}"),
    "rec.delete_confirm": _s(
        "Permanently delete the {count} test recording files in {folder}? This cannot be undone.",
        "Eliminare definitivamente i {count} file delle registrazioni di prova in {folder}? L'operazione non si può annullare.",
        "Die {count} Dateien der Testaufnahmen in {folder} endgültig löschen? Das lässt sich nicht rückgängig machen.",
        "Supprimer définitivement les {count} fichiers d'enregistrements de test dans {folder} ? Cette action est irréversible.",
        "¿Eliminar definitivamente los {count} archivos de grabaciones de prueba en {folder}? No se puede deshacer."),
    "rec.deleted": _s("Test recordings deleted ({count} files).", "Registrazioni di prova eliminate ({count} file).",
                      "Testaufnahmen gelöscht ({count} Dateien).", "Enregistrements de test supprimés ({count} fichiers).",
                      "Grabaciones de prueba eliminadas ({count} archivos)."),
    "enrol.cannot": _s("Cannot record: {reason}", "Impossibile registrare: {reason}", "Aufnahme nicht möglich: {reason}",
                       "Enregistrement impossible : {reason}", "No se puede grabar: {reason}"),
    "enrol.no_mic": _s("Cannot record: the microphone is not running.", "Impossibile registrare: il microfono non è attivo.",
                       "Aufnahme nicht möglich: Das Mikrofon läuft nicht.",
                       "Enregistrement impossible : le microphone n'est pas actif.",
                       "No se puede grabar: el micrófono no está activo."),
    "enrol.cancelled": _s("Recording cancelled.", "Registrazione annullata.", "Aufnahme abgebrochen.",
                          "Enregistrement annulé.", "Grabación cancelada."),
    "enrol.done": _s("Voice recorded ({seconds} s of speech). The voice filter is on.",
                     "Voce registrata ({seconds} s di parlato). Il filtro delle voci è attivo.",
                     "Stimme aufgenommen ({seconds} s Sprache). Der Stimmenfilter ist an.",
                     "Voix enregistrée ({seconds} s de parole). Le filtre de voix est activé.",
                     "Voz grabada ({seconds} s de habla). El filtro de voces está activado."),
    "enrol.failed": _s("Recording failed: {error}", "Registrazione non riuscita: {error}",
                       "Aufnahme fehlgeschlagen: {error}", "Échec de l'enregistrement : {error}", "Error al grabar: {error}"),
    "enrol.deleted": _s("Voiceprint deleted.", "Impronta vocale eliminata.", "Stimmabdruck gelöscht.",
                        "Empreinte vocale supprimée.", "Huella de voz eliminada."),
    "enrol.none": _s("No voiceprint to delete.", "Nessuna impronta vocale da eliminare.", "Kein Stimmabdruck zum Löschen.",
                     "Aucune empreinte vocale à supprimer.", "No hay huella de voz que eliminar."),
    "enrol.dialog_title": _s("CleanMyMic - record your voice", "CleanMyMic - registra la tua voce",
                             "CleanMyMic - Stimme aufnehmen", "CleanMyMic - enregistrer votre voix",
                             "CleanMyMic - grabar tu voz"),
    "enrol.cannot_start": _s("Could not start the recording.", "Impossibile avviare la registrazione.",
                             "Die Aufnahme konnte nicht gestartet werden.", "Impossible de démarrer l'enregistrement.",
                             "No se pudo iniciar la grabación."),
    "enrol.text": _s(
        "Read this aloud at your normal speaking volume, in the room and with the headset you use for calls:\n"
        "\"Good morning everyone. Let me share my screen and go through the plan for this week. First the numbers from the last "
        "release, then the open questions, and at the end the dates. If anything is unclear, stop me at any point and ask.\"\n"
        "Keep going (repeat it, or just talk about your day) until the progress reaches 100%. The progress only advances while you are actually speaking.",
        "Leggi ad alta voce a volume normale, nella stanza e con le cuffie che usi per le chiamate:\n"
        "«Buongiorno a tutti. Condivido lo schermo e riepiloghiamo il piano di questa settimana. Prima i numeri dell'ultima "
        "versione, poi le questioni aperte e infine le date. Se qualcosa non è chiaro, fermatemi in qualsiasi momento e chiedete.»\n"
        "Continua (ripetilo, o racconta la tua giornata) finché l'avanzamento arriva al 100%. L'avanzamento sale solo mentre parli davvero.",
        "Lies das Folgende laut in normaler Lautstärke vor, im selben Raum und mit dem Headset, das du für Anrufe benutzt:\n"
        "„Guten Morgen zusammen. Ich teile meinen Bildschirm und gehe den Plan für diese Woche durch. Zuerst die Zahlen des "
        "letzten Releases, dann die offenen Fragen und am Ende die Termine. Wenn etwas unklar ist, unterbrecht mich jederzeit "
        "und fragt nach.“\n"
        "Mach weiter (wiederhole den Text oder erzähle von deinem Tag), bis der Fortschritt 100 % erreicht. Der Fortschritt steigt nur, solange du wirklich sprichst.",
        "Lisez ceci à voix haute, à votre volume habituel, dans la pièce et avec le casque que vous utilisez pour vos appels :\n"
        "« Bonjour à tous. Je partage mon écran et je passe en revue le plan de cette semaine. D'abord les chiffres de la "
        "dernière version, puis les questions ouvertes et enfin les dates. Si quelque chose n'est pas clair, interrompez-moi à "
        "tout moment et posez vos questions. »\n"
        "Continuez (répétez le texte ou parlez de votre journée) jusqu'à ce que la progression atteigne 100 %. La progression n'avance que lorsque vous parlez vraiment.",
        "Lee esto en voz alta, con tu volumen normal, en la misma sala y con los auriculares que usas en tus llamadas:\n"
        "«Buenos días a todos. Voy a compartir mi pantalla y repasar el plan de esta semana. Primero las cifras de la última "
        "versión, después las dudas abiertas y al final las fechas. Si algo no queda claro, interrumpidme en cualquier momento "
        "y preguntad.»\n"
        "Sigue (repítelo o cuenta cómo ha ido tu día) hasta que el progreso llegue al 100 %. El progreso solo avanza mientras hablas de verdad."),
    # ---- dialogs ----
    "dlg.tray_menu": _s("the tray menu", "il menu della tray", "das Tray-Menü", "le menu de la zone de notification",
                        "el menú de la bandeja"),
    "dlg.already_running": _s("CleanMyMic is already running (look for its icon in the tray).",
                              "CleanMyMic è già in esecuzione (cerca la sua icona nella tray).",
                              "CleanMyMic läuft bereits (suche das Symbol im Tray).",
                              "CleanMyMic est déjà en cours d'exécution (cherchez son icône dans la zone de notification).",
                              "CleanMyMic ya se está ejecutando (busca su icono en la bandeja)."),
    "dlg.first_run": _s(
        "CleanMyMic is running in the notification area (tray), next to the clock.\n\n"
        "1. In Meet, Teams or Discord choose \"CABLE Output\" as the microphone and switch the app's own noise "
        "suppression off.\n"
        "2. Click the tray icon, or press {hotkey}, to switch the noise cancellation on and off.\n"
        "3. Right-click the icon to choose the microphone, the language and the other options.\n\n"
        "Everything runs locally; nothing is recorded or sent anywhere.",
        "CleanMyMic è attivo nell'area di notifica (tray), accanto all'orologio.\n\n"
        "1. In Meet, Teams o Discord scegli «CABLE Output» come microfono e disattiva la soppressione del rumore dell'app.\n"
        "2. Clicca l'icona nella tray, o premi {hotkey}, per attivare e disattivare la cancellazione del rumore.\n"
        "3. Clic destro sull'icona per scegliere il microfono, la lingua e le altre opzioni.\n\n"
        "Tutto funziona in locale; nulla viene registrato né inviato altrove.",
        "CleanMyMic läuft im Infobereich (Tray) neben der Uhr.\n\n"
        "1. Wähle in Meet, Teams oder Discord „CABLE Output“ als Mikrofon und schalte die eigene Geräuschunterdrückung "
        "der App aus.\n"
        "2. Klicke auf das Tray-Symbol oder drücke {hotkey}, um die Geräuschunterdrückung ein- und auszuschalten.\n"
        "3. Rechtsklick auf das Symbol, um Mikrofon, Sprache und weitere Optionen zu wählen.\n\n"
        "Alles läuft lokal; nichts wird aufgezeichnet oder irgendwohin gesendet.",
        "CleanMyMic fonctionne dans la zone de notification, à côté de l'horloge.\n\n"
        "1. Dans Meet, Teams ou Discord, choisissez « CABLE Output » comme microphone et désactivez la suppression de bruit "
        "propre à l'application.\n"
        "2. Cliquez sur l'icône ou appuyez sur {hotkey} pour activer ou désactiver la suppression du bruit.\n"
        "3. Clic droit sur l'icône pour choisir le microphone, la langue et les autres options.\n\n"
        "Tout fonctionne en local ; rien n'est enregistré ni envoyé ailleurs.",
        "CleanMyMic se está ejecutando en el área de notificaciones (bandeja), junto al reloj.\n\n"
        "1. En Meet, Teams o Discord elige «CABLE Output» como micrófono y desactiva la supresión de ruido propia de la "
        "aplicación.\n"
        "2. Haz clic en el icono, o pulsa {hotkey}, para activar o desactivar la cancelación de ruido.\n"
        "3. Clic derecho en el icono para elegir el micrófono, el idioma y las demás opciones.\n\n"
        "Todo se ejecuta en local; no se graba ni se envía nada."),
    "dlg.no_cable": _s(
        "CleanMyMic needs the free VB-Audio Virtual Cable driver (the \"CABLE Input\" device was not found).\n\n"
        "Install it from {url} (run its setup as administrator and restart Windows), then CleanMyMic will connect by itself.\n\n"
        "VB-Cable is donationware: free for personal use; a license is required for professional or company use.\n\n"
        "Open the download page now?",
        "CleanMyMic ha bisogno del driver gratuito VB-Audio Virtual Cable (il dispositivo «CABLE Input» non è stato trovato).\n\n"
        "Installalo da {url} (esegui il setup come amministratore e riavvia Windows), poi CleanMyMic si collegherà da solo.\n\n"
        "VB-Cable è donationware: gratuito per uso personale; per uso professionale o aziendale serve una licenza.\n\n"
        "Aprire ora la pagina di download?",
        "CleanMyMic benötigt den kostenlosen Treiber VB-Audio Virtual Cable (das Gerät „CABLE Input“ wurde nicht gefunden).\n\n"
        "Installiere ihn von {url} (Setup als Administrator ausführen und Windows neu starten), danach verbindet sich "
        "CleanMyMic automatisch.\n\n"
        "VB-Cable ist Donationware: für den privaten Gebrauch kostenlos; für berufliche oder geschäftliche Nutzung ist eine "
        "Lizenz erforderlich.\n\n"
        "Downloadseite jetzt öffnen?",
        "CleanMyMic a besoin du pilote gratuit VB-Audio Virtual Cable (le périphérique « CABLE Input » est introuvable).\n\n"
        "Installez-le depuis {url} (lancez l'installation en tant qu'administrateur et redémarrez Windows), puis CleanMyMic "
        "se connectera tout seul.\n\n"
        "VB-Cable est un donationware : gratuit pour un usage personnel ; une licence est requise pour un usage professionnel "
        "ou en entreprise.\n\n"
        "Ouvrir la page de téléchargement maintenant ?",
        "CleanMyMic necesita el controlador gratuito VB-Audio Virtual Cable (no se encontró el dispositivo «CABLE Input»).\n\n"
        "Instálalo desde {url} (ejecuta el instalador como administrador y reinicia Windows); después CleanMyMic se conectará "
        "solo.\n\n"
        "VB-Cable es donationware: gratuito para uso personal; para uso profesional o empresarial se requiere una licencia.\n\n"
        "¿Abrir ahora la página de descarga?"),
}
