/** @odoo-module **/
import { isMacOS } from "@web/core/browser/feature_detection";
import { CommandPalette } from "@web/core/commands/command_palette";
import { HotkeyCommandItem } from "@web/core/commands/default_providers";
import { patch } from "@web/core/utils/patch";
import { NavBar } from "@web/webclient/navbar/navbar";

// Key caps shown for a hotkey: [label, full name]. Odoo matches "control" to
// Cmd and "alt" to Control on macOS (see hotkey_utils), so the same remapping
// is applied before naming the keys.
const MAC_KEYS = {
    command: ["⌘", "Command"],
    control: ["⌃", "Control"],
    alt: ["⌥", "Option"],
    shift: ["⇧", "Shift"],
};
const KEYS = {
    control: ["Ctrl", "Control"],
    alt: ["Alt", "Alt"],
    shift: ["Shift", "Shift"],
};
const NAMED_KEYS = {
    enter: ["⏎", "Enter"],
    escape: ["Esc", "Escape"],
    arrowup: ["↑", "Up"],
    arrowdown: ["↓", "Down"],
    arrowleft: ["←", "Left"],
    arrowright: ["→", "Right"],
    space: ["Space", "Space"],
    tab: ["Tab", "Tab"],
};

/**
 * Return the key caps of an Odoo hotkey string such as "alt+shift+a".
 *
 * @param {string} hotkey
 * @param {boolean} [mac]
 * @returns {{label: string, title: string}[]}
 */
export function qingHotkeyKeys(hotkey, mac = isMacOS()) {
    return (hotkey || "").split("+").filter(Boolean).map((key) => {
        let name = key.toLowerCase();
        if (mac) {
            name = name === "control" ? "command" : name === "alt" ? "control" : name;
        }
        const known = (mac ? MAC_KEYS : KEYS)[name] || NAMED_KEYS[name];
        if (known) {
            return { label: known[0], title: known[1] };
        }
        const label = name.length === 1 ? name.toUpperCase() : name.charAt(0).toUpperCase() + name.slice(1);
        return { label, title: label };
    });
}

patch(CommandPalette.prototype, {
    onKeyDown(event) {
        if (event.key === "Escape") {
            event.stopPropagation();
            this.props.close();
            return;
        }
        super.onKeyDown(event);
    },
});

patch(HotkeyCommandItem.prototype, {
    qingKeys(props) {
        return qingHotkeyKeys(props.hotkey);
    },
});

patch(NavBar.prototype, {
    /** Key caps of the command palette shortcut (Odoo's "control+k"). */
    get qingCommandKeys() {
        return qingHotkeyKeys("control+k");
    },
    get qingCommandShortcut() {
        return isMacOS() ? "Meta+K" : "Control+K";
    },
});
