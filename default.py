"""Deterministic local installer invoked through Kodi's native JSON-RPC API."""

import json
import os
import sys
import base64
import xml.etree.ElementTree as ET

import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

DUSKMATE_ANDROID_PACKAGE = "com.duskmate.tv"
DUSKMATE_RETURN_URI = "expansionkit://open"
DUSKMATE_LAUNCHER_PACKAGE = "com.duskmate.launcher"
KODI_ANDROID_PACKAGE = "org.xbmc.kodi"


def return_to_duskmate():
    """Return to the existing Duskmate task through its exported TV deep link.

    Some Google TV builds do not resolve a package-only StartAndroidActivity call to a
    Leanback activity consistently.  The explicit VIEW URI is handled by MainActivity and,
    with no title id, deliberately preserves whichever Duskmate screen was already open.
    """
    xbmc.executebuiltin(
        "StartAndroidActivity({},android.intent.action.VIEW,,{})".format(
            DUSKMATE_ANDROID_PACKAGE,
            DUSKMATE_RETURN_URI,
        )
    )
    # Some vendor builds acknowledge the explicit deep link without moving the existing TV
    # task to the foreground. The package launch is an idempotent fallback to that same task.
    xbmc.sleep(500)
    xbmc.executebuiltin("StartAndroidActivity({})".format(DUSKMATE_ANDROID_PACKAGE))


def return_to_package(package):
    if package == DUSKMATE_ANDROID_PACKAGE:
        return_to_duskmate()
    else:
        xbmc.executebuiltin("StartAndroidActivity({})".format(package))


ADDONS = (
    ("skin.duskmate", "0.3.8"),
    ("plugin.video.duskmate", "6.21.5.44"),
    ("service.duskmate.upnext", "1.4.1.2"),
)
EMBEDDED_DEPENDENCIES = (
    ("script.module.duskmate.infotagger", "0.1.0.2"),
    ("script.module.duskmate.common", "0.2.39.2"),
)
OFFICIAL_DEPENDENCIES = (
    ("script.module.requests", "2.9.1"),
    ("script.module.pil", "1.1.7"),
    ("script.module.addon.signals", "0.0.6"),
    ("script.module.qrcode", "6.1.0"),
)
TRAKT_ADDON = ("script.module.duskmate.sync.trakt", "1.2.9.11")
BACKUP_ADDON = ("script.duskmate.backup", "0.1.2")
MARKER = xbmcvfs.translatePath(
    "special://profile/addon_data/script.duskmate.installer/bootstrap-1.0.20.done"
)
RUNNING_PROPERTY = "Duskmate.InstallerRunning.1.0.20"

PINNED_PACKAGES = dict(
    ADDONS + EMBEDDED_DEPENDENCIES + (TRAKT_ADDON, BACKUP_ADDON)
)

# Exact product-owned packages.  The uninstall route intentionally does not discover packages
# by filesystem wildcard: a future third-party add-on must never be removed merely because its
# name happens to contain "duskmate".
DUSKMATE_PACKAGES = (
    "service.duskmate.upnext",
    "script.duskmate.backup",
    "script.module.duskmate.sync.trakt",
    "script.module.duskmate.sync.kodi",
    "script.module.duskmate.sync.mdblist",
    "script.module.duskmate.sync.tvdb",
    "plugin.video.duskmate",
    "script.module.duskmate.infotagger",
    "script.module.duskmate.common",
    "skin.duskmate",
    "repository.duskmate",
    "script.duskmate.installer",
)

BACKUP_PROPERTY = "Duskmate.Backup.Payload"
TRANSITION_WINDOW_ID = 1111
TRANSITION_ACTIVE = "Duskmate.Transition.Active"
TRANSITION_TITLE = "Duskmate.Transition.Title"
TRANSITION_ARTWORK = "Duskmate.Transition.Artwork"


def show_playback_transition(title="", artwork=""):
    """Show the skin-owned Duskmate → Kodi hand-off until video starts or times out."""
    window = xbmcgui.Window(10000)
    window.setProperty(TRANSITION_TITLE, title[:180])
    window.setProperty(TRANSITION_ARTWORK, artwork[:2048])
    window.setProperty(TRANSITION_ACTIVE, "true")
    xbmc.executebuiltin("ActivateWindow({})".format(TRANSITION_WINDOW_ID))

    monitor = xbmc.Monitor()
    player = xbmc.Player()
    for _ in range(180):
        if monitor.abortRequested() or player.isPlayingVideo():
            break
        if monitor.waitForAbort(0.25):
            break
    xbmc.executebuiltin("Dialog.Close({},true)".format(TRANSITION_WINDOW_ID))
    window.clearProperty(TRANSITION_ACTIVE)
    window.clearProperty(TRANSITION_TITLE)
    window.clearProperty(TRANSITION_ARTWORK)


def backup_duskmate_configuration():
    """Expose a small settings snapshot through a Kodi window property for local RPC.

    Only exact product-owned, currently installed add-ons are included. Kodi databases,
    sources, media, thumbnails and unrelated add-ons are deliberately outside this format.
    """
    components = {}
    for addon_id in DUSKMATE_PACKAGES:
        if not installed_version(addon_id):
            continue
        settings_path = xbmcvfs.translatePath(
            "special://profile/addon_data/{}/settings.xml".format(addon_id)
        )
        values = {}
        if xbmcvfs.exists(settings_path):
            try:
                root = ET.parse(settings_path).getroot()
                for node in root.findall(".//setting"):
                    setting_id = node.attrib.get("id", "")
                    if setting_id:
                        values[setting_id] = node.text or node.attrib.get("value", "")
            except (ET.ParseError, OSError):
                xbmc.log("Duskmate installer: could not read {}".format(settings_path), xbmc.LOGWARNING)
        components[addon_id] = {
            "version": installed_version(addon_id),
            "settings": values,
        }
    payload = json.dumps({
        "format": "duskmate-kodi-configuration",
        "schema": 1,
        "components": components,
        "kodi": {
            "skin": xbmc.getSkinDir(),
        },
    }, separators=(",", ":"))
    encoded = base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")
    xbmcgui.Window(10000).setProperty(BACKUP_PROPERTY, encoded)


def restore_duskmate_configuration(encoded):
    """Restore allowlisted settings only when that exact component is installed."""
    try:
        padded = encoded + "=" * ((4 - len(encoded) % 4) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if payload.get("format") != "duskmate-kodi-configuration" or payload.get("schema") != 1:
            raise ValueError("unsupported backup")
        components = payload.get("components", {})
        restored = []
        for addon_id in DUSKMATE_PACKAGES:
            component = components.get(addon_id)
            if not component or not installed_version(addon_id):
                continue
            addon = xbmcaddon.Addon(addon_id)
            for setting_id, value in component.get("settings", {}).items():
                if isinstance(setting_id, str) and isinstance(value, (str, int, float, bool)):
                    addon.setSetting(setting_id, str(value))
            restored.append(addon_id)
        backed_skin = payload.get("kodi", {}).get("skin", "")
        if (
            backed_skin == "skin.duskmate"
            and installed_version("skin.duskmate")
            and xbmc.getSkinDir() != "skin.duskmate"
        ):
            if not activate_skin(xbmc.Monitor()):
                xbmc.log(
                    "Duskmate installer: settings restored but backed-up Duskmate skin could not be activated",
                    xbmc.LOGWARNING,
                )
        xbmc.log("Duskmate installer: restored settings for {}".format(", ".join(restored)), xbmc.LOGINFO)
        return True
    except Exception as exc:
        xbmc.log("Duskmate installer: restore failed: {}".format(exc), xbmc.LOGERROR)
        return False
def installed(addon_id):
    return xbmc.getCondVisibility("System.HasAddon({})".format(addon_id))


def json_rpc(method, params):
    """Run a Kodi JSON-RPC mutation and accept only an explicit successful result."""
    response = json.loads(xbmc.executeJSONRPC(json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": params,
    })))
    return "error" not in response and response.get("result") is not None


def enable_addon(addon_id):
    # EnableAddon is not a supported built-in on all Kodi 21/22 builds. The JSON-RPC method is
    # stable, reports failure, and avoids treating an extracted-but-disabled package as ready.
    return json_rpc("Addons.SetAddonEnabled", {"addonid": addon_id, "enabled": True})


def installed_version(addon_id):
    addon_xml = xbmcvfs.translatePath(
        "special://home/addons/{}/addon.xml".format(addon_id)
    )
    try:
        # Both System.HasAddon and xbmcaddon.Addon can reject a disabled add-on. Its local
        # manifest remains authoritative and lets migrations identify the installed version.
        metadata = ET.parse(addon_xml).getroot()
        if metadata.attrib.get("id") == addon_id:
            return metadata.attrib.get("version", "")
    except (ET.ParseError, OSError):
        pass
    try:
        return xbmcaddon.Addon(addon_id).getAddonInfo("version")
    except RuntimeError:
        return ""


def ready(addon_id, expected_version):
    # A freshly extracted add-on can already have a readable addon.xml while Kodi has not
    # registered or enabled it yet. Treating that state as ready lets the bootstrapper race
    # ahead and leaves the helper and its renamed dependencies disabled on a clean install.
    return installed_version(addon_id) == expected_version and installed(addon_id)


def wait_for(addon_id, expected_version, monitor, seconds=180):
    for _ in range(seconds * 2):
        if ready(addon_id, expected_version):
            return True
        if monitor.waitForAbort(0.5):
            return False
    return False


def foreground_kodi(monitor):
    """Bring Kodi forward only for a native confirmation owned by Kodi."""
    xbmc.executebuiltin("StartAndroidActivity({})".format(KODI_ANDROID_PACKAGE))
    return not monitor.waitForAbort(0.75)


def approve_native_confirmation(monitor):
    """Approve the exact Kodi confirmation and wait until it has closed."""
    for _ in range(10):
        if not xbmc.getCondVisibility("Window.IsActive(yesnodialog)"):
            return True
        if monitor.waitForAbort(0.05):
            return False
    # DialogConfirm control ids differ across Kodi/skin combinations. SendClick is the safest
    # first attempt; if that exact yes/no dialog remains, move from Kodi's default negative
    # button to the affirmative button and select it. Never issue these actions on another
    # window. The calling install operation was explicitly approved in Duskmate.
    if xbmc.getCondVisibility("Window.IsActive(yesnodialog)"):
        xbmc.executebuiltin("Action(Left)")
        if monitor.waitForAbort(0.1):
            return False
    if xbmc.getCondVisibility("Window.IsActive(yesnodialog)"):
        xbmc.executebuiltin("Action(Select)")
    for _ in range(40):
        if not xbmc.getCondVisibility("Window.IsActive(yesnodialog)"):
            return True
        if monitor.waitForAbort(0.05):
            return False
    xbmc.log(
        "Duskmate installer: native confirmation did not close after approval",
        xbmc.LOGERROR,
    )
    return False


def install(addon_id, expected_version, monitor):
    current = installed_version(addon_id) or "not installed"
    xbmc.log(
        "Duskmate installer: installing/updating {} from {} to {}".format(
            addon_id, current, expected_version
        ),
        xbmc.LOGINFO,
    )
    xbmc.executebuiltin("UpdateAddonRepos")
    if monitor.waitForAbort(1):
        return False
    if not foreground_kodi(monitor):
        return False
    xbmc.executebuiltin("InstallAddon({})".format(addon_id))
    refresh_tick = 0
    for _ in range(720):
        if xbmc.getCondVisibility("Window.IsActive(yesnodialog)"):
            xbmc.executebuiltin("SendClick(10100,11)")
            if not approve_native_confirmation(monitor):
                return False
        # Refresh Kodi's add-on registry once per second rather than flooding it four times
        # per second while a package is being downloaded or unpacked.
        if refresh_tick % 4 == 0:
            xbmc.executebuiltin("UpdateLocalAddons")
            if installed_version(addon_id):
                enable_addon(addon_id)
        # UpdateAddonRepos is asynchronous. On a clean Kodi profile the first InstallAddon
        # request can run before the freshly installed repository index has been registered,
        # producing "Unknown addon id". Reissue the same idempotent request at a bounded
        # interval while the exact pinned version is still absent. This also recovers from a
        # repository refresh that completed after the initial request without flooding Kodi.
        if refresh_tick and refresh_tick % 120 == 0 and not installed_version(addon_id):
            xbmc.executebuiltin("UpdateAddonRepos")
            xbmc.executebuiltin("InstallAddon({})".format(addon_id))
        refresh_tick += 1
        if ready(addon_id, expected_version):
            return True
        if monitor.waitForAbort(0.25):
            return False
    return False


def ensure_official_dependency(addon_id, minimum_version, monitor, seconds=90):
    """Install only dependencies distributed by Kodi's official repository."""
    if installed_version(addon_id):
        return True
    xbmc.log(
        "Duskmate installer: requesting official dependency {} >= {}".format(
            addon_id, minimum_version
        ),
        xbmc.LOGINFO,
    )
    if not foreground_kodi(monitor):
        return False
    xbmc.executebuiltin("InstallAddon({})".format(addon_id))
    for _ in range(seconds * 4):
        if installed_version(addon_id):
            return True
        # InstallAddon opens Kodi's native confirmation dialog on a clean profile. The viewer
        # already approved this exact dependency through Duskmate's package-specific Install
        # action. Confirm only DialogConfirm's affirmative control; never send a generic Select
        # to whichever Kodi window happens to be visible.
        if xbmc.getCondVisibility("Window.IsActive(yesnodialog)"):
            xbmc.executebuiltin("SendClick(10100,11)")
            if not approve_native_confirmation(monitor):
                return False
        if monitor.waitForAbort(0.25):
            return False
    return False


def activate_skin(monitor):
    """Activate only the pinned Duskmate skin and accept only Kodi's exact confirm dialog."""
    if xbmc.getSkinDir() == "skin.duskmate":
        return True
    # A freshly extracted skin can already be visible on disk while Kodi's add-on database is
    # still replacing its old snapshot. The first enable request then reports "Unknown addon"
    # even though UpdateLocalAddons registers it moments later. Retry this bounded, idempotent
    # registration step instead of aborting the whole approved deployment on that race.
    enabled = False
    for _ in range(120):
        xbmc.executebuiltin("UpdateLocalAddons")
        if enable_addon("skin.duskmate"):
            enabled = True
            break
        if monitor.waitForAbort(0.25):
            return False
    if not enabled:
        return False
    if not foreground_kodi(monitor):
        return False
    # Settings.SetSettingValue routes through Kodi's setting control and can open an
    # "Add-on required" download prompt even after the pinned skin has been installed and
    # enabled. LoadSkin is Kodi's dedicated skin built-in: it switches only to the already
    # registered add-on and avoids treating activation as another installation request.
    xbmc.executebuiltin("LoadSkin(skin.duskmate)", True)
    # Kodi 21 on some Android TV firmware acknowledges LoadSkin before its GUI thread applies
    # the registered skin. Give that dedicated route a bounded chance first, then use the same
    # setting mutation Kodi's Interface screen uses. At this point the exact pinned add-on has
    # already been registered and enabled, so the fallback cannot be interpreted as a download.
    for _ in range(20):
        if xbmc.getSkinDir() == "skin.duskmate":
            break
        if monitor.waitForAbort(0.25):
            return False
    if xbmc.getSkinDir() != "skin.duskmate" and not json_rpc("Settings.SetSettingValue", {
        "setting": "lookandfeel.skin",
        "value": "skin.duskmate",
    }):
        return False
    stable_polls = 0
    for _ in range(120):
        if xbmc.getCondVisibility("Window.IsActive(yesnodialog)"):
            # DialogConfirm control 11 is the affirmative button. SendClick targets that exact
            # window/control pair and cannot activate a different Kodi screen accidentally.
            xbmc.executebuiltin("SendClick(10100,11)")
            if not approve_native_confirmation(monitor):
                return False
            stable_polls = 0
        elif xbmc.getSkinDir() == "skin.duskmate":
            # Kodi can show a second "keep this skin?" dialog shortly after the new skin first
            # becomes visible. Do not report success during that transient window; require five
            # stable seconds with the intended skin active and no pending confirmation.
            stable_polls += 1
            if stable_polls >= 20:
                return True
        else:
            stable_polls = 0
        if monitor.waitForAbort(0.25):
            return False
    return False


def _deploy(
    include_skin=False,
    include_helper=True,
    include_upnext=False,
    include_trakt=False,
    include_backup=False,
    skin_only=False,
    return_package=DUSKMATE_ANDROID_PACKAGE,
):
    monitor = xbmc.Monitor()
    # Kodi leaves the Install-from-ZIP file browser open after the repository
    # has been approved. That modal blocks InstallAddon built-ins even while
    # Kodi is in the background, so close only that dialog before deployment.
    xbmc.executebuiltin("Dialog.Close(filebrowser,true)")
    monitor.waitForAbort(0.5)
    xbmc.log("Duskmate installer: installing approved repository packages", xbmc.LOGINFO)

    if skin_only:
        include_skin = True
        include_helper = False
        include_upnext = False

    if include_helper:
        # Kodi's native confirmation window is considered active only while Kodi's Android
        # activity owns the foreground. The caller deliberately brings Kodi forward for this
        # short, security-sensitive phase. Returning to Duskmate before InstallAddon finishes
        # leaves a hidden dialog that cannot be targeted by Window.IsActive on Android TV.
        for addon_id, minimum_version in OFFICIAL_DEPENDENCIES:
            if not ensure_official_dependency(addon_id, minimum_version, monitor):
                xbmc.log(
                    "Duskmate installer: official dependency unavailable: {}".format(addon_id),
                    xbmc.LOGERROR,
                )
                return

    # Preserve the product setup order approved by the viewer: visual integration first,
    # then the core media helper, followed by independently selected enhancements.
    packages = ()
    if include_skin:
        packages += (ADDONS[0],)
    if include_helper:
        packages += EMBEDDED_DEPENDENCIES + (ADDONS[1],)
    if include_upnext:
        packages += (ADDONS[2],)
    if include_trakt:
        packages += (TRAKT_ADDON,)
    if include_backup:
        packages += (BACKUP_ADDON,)
    for addon_id, expected_version in packages:
        if monitor.abortRequested():
            return
        if not ready(addon_id, expected_version):
            if not install(addon_id, expected_version, monitor):
                xbmc.log("Duskmate installer: installation timed out for {}".format(addon_id), xbmc.LOGERROR)
                return
        if not wait_for(addon_id, expected_version, monitor):
            xbmc.log("Duskmate installer: installation timed out for {}".format(addon_id), xbmc.LOGERROR)
            return
        # Kodi can retain a dependency on disk but leave it disabled after replacing a renamed
        # module. Enable every approved package even when its pinned files were already present,
        # then refresh local add-on metadata before the helper is first invoked.
        enable_addon(addon_id)
        xbmc.executebuiltin("UpdateLocalAddons")
        monitor.waitForAbort(0.25)
        if addon_id == "skin.duskmate" and not activate_skin(monitor):
            xbmc.log("Duskmate installer: Duskmate skin activation failed", xbmc.LOGERROR)
            return

    return_to_package(return_package)
    monitor.waitForAbort(0.5)

    parent = os.path.dirname(MARKER)
    if not xbmcvfs.exists(parent):
        xbmcvfs.mkdirs(parent)
    marker = xbmcvfs.File(MARKER, "w")
    marker.write("complete\n")
    marker.close()
    xbmc.log(
        "Duskmate installer: approved deployment complete "
        "(helper={}, skin={}, upnext={}, trakt={}, backup={})".format(
            include_helper, include_skin, include_upnext, include_trakt, include_backup
        ),
        xbmc.LOGINFO,
    )


def deploy(
    force=False,
    include_skin=False,
    include_helper=True,
    include_upnext=False,
    include_trakt=False,
    include_backup=False,
    skin_only=False,
    return_package=DUSKMATE_ANDROID_PACKAGE,
):
    if os.path.exists(MARKER) and not force:
        return

    window = xbmcgui.Window(10000)
    if window.getProperty(RUNNING_PROPERTY) == "true":
        return
    window.setProperty(RUNNING_PROPERTY, "true")
    try:
        _deploy(
            include_skin=include_skin,
            include_helper=include_helper,
            include_upnext=include_upnext,
            include_trakt=include_trakt,
            include_backup=include_backup,
            skin_only=skin_only,
            return_package=return_package,
        )
    finally:
        window.clearProperty(RUNNING_PROPERTY)
        # Kodi is the foreground app, so Android permits this hand-off even when Android would
        # reject a background activity launch made directly by Duskmate itself.
        return_to_package(return_package)


def arguments():
    """Accept Kodi's object-style key=value arguments and simple positional arguments."""
    values = {}
    positional = []
    for value in sys.argv[1:]:
        if "=" in value:
            key, item = value.split("=", 1)
            values[key.strip().lower()] = item.strip()
        else:
            positional.append(value.strip().lower())
    if positional and "action" not in values:
        values["action"] = positional[0]
    if len(positional) > 1 and "addonid" not in values:
        values["addonid"] = positional[1]
    return values


def enabled(values, key):
    return values.get(key, "").lower() in ("1", "true", "yes", "on")


def remove_tree(path):
    """Remove one exact Kodi directory and report whether it is now absent."""
    if not xbmcvfs.exists(path):
        return True
    xbmcvfs.rmdir(path, True)
    return not xbmcvfs.exists(path)


def uninstall_duskmate(return_package=DUSKMATE_ANDROID_PACKAGE):
    """Remove only product-owned Kodi packages while preserving the user's Kodi profile.

    This is deliberately an explicit installer action.  It does not touch Kodi's video/music
    databases, sources, thumbnails, unrelated add-ons, or generated library media.
    """
    monitor = xbmc.Monitor()
    failures = []

    # Kodi cannot remove its active skin.  Move to the stock skin first and allow its resources
    # to settle before deleting the Duskmate skin package.
    if xbmc.getSkinDir() == "skin.duskmate":
        if not json_rpc("Settings.SetSettingValue", {
            "setting": "lookandfeel.skin",
            "value": "skin.estuary",
        }):
            xbmc.log("Duskmate installer: could not request the Estuary skin", xbmc.LOGERROR)
            return

        # Kodi asks whether the newly selected skin should be kept. The uninstall action is
        # already an explicit user-approved operation, so approve that exact native dialog just
        # as the install path approves activation of the Duskmate skin. Without this, Kodi can
        # briefly report Estuary and then revert while the script waits, leaving the active skin
        # package impossible to remove.
        stable_polls = 0
        for _ in range(120):
            if xbmc.getCondVisibility("Window.IsActive(yesnodialog)"):
                xbmc.executebuiltin("SendClick(10100,11)")
                if not approve_native_confirmation(monitor):
                    xbmc.log("Duskmate installer: Estuary confirmation failed", xbmc.LOGERROR)
                    return
                stable_polls = 0
            elif xbmc.getSkinDir() == "skin.estuary":
                stable_polls += 1
                if stable_polls >= 20:
                    break
            else:
                stable_polls = 0
            if monitor.waitForAbort(0.25):
                return
        if xbmc.getSkinDir() != "skin.estuary":
            xbmc.log("Duskmate installer: could not leave the active Duskmate skin", xbmc.LOGERROR)
            return

    # Disable first so no service can race its own removal.  Remove the executable bridge last;
    # Python has already loaded this module, so the current invocation can finish safely.
    for addon_id in DUSKMATE_PACKAGES:
        if addon_id != "script.duskmate.installer" and installed_version(addon_id):
            json_rpc("Addons.SetAddonEnabled", {"addonid": addon_id, "enabled": False})

    for addon_id in DUSKMATE_PACKAGES:
        if addon_id == "script.duskmate.installer":
            continue
        addon_path = xbmcvfs.translatePath("special://home/addons/{}/".format(addon_id))
        data_path = xbmcvfs.translatePath("special://profile/addon_data/{}/".format(addon_id))
        if not remove_tree(addon_path):
            failures.append(addon_path)
        if not remove_tree(data_path):
            failures.append(data_path)

    # Remove only cached packages whose filename starts with one of the exact package IDs.
    packages_path = xbmcvfs.translatePath("special://home/addons/packages/")
    _, package_files = xbmcvfs.listdir(packages_path)
    for filename in package_files:
        if any(filename.startswith(addon_id + "-") for addon_id in DUSKMATE_PACKAGES):
            xbmcvfs.delete(os.path.join(packages_path, filename))

    installer_data = xbmcvfs.translatePath(
        "special://profile/addon_data/script.duskmate.installer/"
    )
    installer_path = xbmcvfs.translatePath(
        "special://home/addons/script.duskmate.installer/"
    )
    if not remove_tree(installer_data):
        failures.append(installer_data)
    if not remove_tree(installer_path):
        failures.append(installer_path)

    xbmc.executebuiltin("UpdateLocalAddons")
    xbmc.log(
        "Duskmate installer: scoped uninstall {}".format(
            "failed: {}".format(", ".join(failures)) if failures else "complete"
        ),
        xbmc.LOGERROR if failures else xbmc.LOGINFO,
    )
    return_to_package(return_package)


def install_pinned_addon(addon_id, return_package=DUSKMATE_ANDROID_PACKAGE):
    """Install one explicitly allowlisted product package through the RPC bridge."""
    expected_version = PINNED_PACKAGES.get(addon_id)
    if not expected_version:
        xbmc.log(
            "Duskmate installer: rejected unsupported package {}".format(addon_id),
            xbmc.LOGERROR,
        )
        return False

    window = xbmcgui.Window(10000)
    if window.getProperty(RUNNING_PROPERTY) == "true":
        return False
    window.setProperty(RUNNING_PROPERTY, "true")
    monitor = xbmc.Monitor()
    try:
        if not ready(addon_id, expected_version):
            if not install(addon_id, expected_version, monitor):
                xbmc.log(
                    "Duskmate installer: installation timed out for {}".format(addon_id),
                    xbmc.LOGERROR,
                )
                return False
        if not wait_for(addon_id, expected_version, monitor):
            return False
        if not enable_addon(addon_id):
            return False
        xbmc.executebuiltin("UpdateLocalAddons")
        if addon_id == "skin.duskmate" and not activate_skin(monitor):
            return False
        xbmc.log(
            "Duskmate installer: pinned package ready: {} {}".format(
                addon_id, expected_version
            ),
            xbmc.LOGINFO,
        )
        return True
    finally:
        window.clearProperty(RUNNING_PROPERTY)
        return_to_package(return_package)


if __name__ == "__main__":
    args = arguments()
    action = args.get("action", "install").lower()
    return_package = args.get("return_package", DUSKMATE_ANDROID_PACKAGE)
    if action == "return":
        return_to_package(return_package)
    elif action == "transition":
        show_playback_transition(args.get("title", ""), args.get("artwork", ""))
    elif action == "backup":
        backup_duskmate_configuration()
    elif action == "restore":
        restore_duskmate_configuration(args.get("payload", ""))
    elif action == "uninstall":
        uninstall_duskmate(return_package=return_package)
    elif action == "install":
        addon_id = args.get("addonid", "")
        if addon_id:
            install_pinned_addon(addon_id, return_package=return_package)
        else:
            deploy(
                force=True,
                include_helper=(enabled(args, "helper") if "helper" in args else True),
                include_skin=enabled(args, "skin"),
                include_upnext=enabled(args, "upnext"),
                include_trakt=enabled(args, "trakt"),
                include_backup=enabled(args, "backup"),
                skin_only=enabled(args, "skin_only"),
                return_package=return_package,
            )
    else:
        xbmc.log("Duskmate installer: unsupported action {}".format(action), xbmc.LOGERROR)
