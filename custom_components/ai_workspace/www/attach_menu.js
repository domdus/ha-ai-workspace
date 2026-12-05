// The paperclip on touch devices: a small menu "Images" / "Files". A file input that accepts
// images and text types makes Android offer only Camera and Files; one with accept="image/*"
// opens the photo picker (gallery). On a desktop the paperclip opens the file dialog directly.

export const IMAGE_ACCEPT = "image/*";
export const FILE_ACCEPT =
  "image/*,.yaml,.yml,.json,.txt,.md,.csv,.xml,.toml,.html,.css,.js,.ts,.py,.log,.cfg,.ini,.conf";

// True on touch screens (coarse pointer or no hover), where the menu is shown.
export function wantsAttachMenu(matchMedia = globalThis.matchMedia) {
  if (typeof matchMedia !== "function") return false;
  try {
    return Boolean(matchMedia("(pointer: coarse)")?.matches || matchMedia("(hover: none)")?.matches);
  } catch (_error) {
    return false;
  }
}

// The entries: which input each one opens.
export const ATTACH_ITEMS = [
  { id: "images", label: "attach_images", icon: "mdi:image-multiple", input: ".image-input" },
  { id: "files", label: "attach_files", icon: "mdi:file-document-outline", input: ".file-input" },
];

// Keyboard in the open menu: the index to focus next, "close" or null (key not used).
export function menuKey(key, index, count) {
  if (key === "Escape" || key === "Tab") return "close";
  if (!count) return null;
  if (key === "ArrowDown") return (index + 1 + count) % count;
  if (key === "ArrowUp") return (index - 1 + count) % count;
  if (key === "Home") return 0;
  if (key === "End") return count - 1;
  return null;
}
