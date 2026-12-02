import { el, SITE_DOMAINS } from "./util.js";
import { icon } from "./icons.js";

const SVG_NS = "http://www.w3.org/2000/svg";

export const ICON_PROVIDERS = [
  { id: "auto", label: "自动匹配（推荐）", placeholder: "留空按站点名自动匹配" },
  { id: "simple-icons", label: "simple-icons", placeholder: "如 x、bluesky、pixiv、patreon" },
  { id: "selfh.st", label: "selfh.st", placeholder: "如 bluesky、x、patreon、pixiv" },
  { id: "dashboardicons", label: "dashboardicons.com", placeholder: "如 bluesky、patreon、reddit" },
  { id: "2fa.directory", label: "2fa.directory", placeholder: "输入域名，如 x.com、patreon.com" },
];

export const ICON_VARIANTS = [
  { id: "auto", label: "自动跟随主题" },
  { id: "normal", label: "普通" },
  { id: "light", label: "亮色" },
  { id: "dark", label: "暗色" },
];

const SITE_ALIASES = {
  x: "twitter",
  bsky: "bluesky",
  kemono: "kemonoparty",
  coomer: "kemonoparty",
  kemonoparty: "kemonoparty",
  e926: "e621",
  sinaweibo: "weibo",
  pixivfanbox: "fanbox",
};

const SIMPLE_ICONS_SLUGS = {
  twitter: "x",
  bluesky: "bluesky",
  pixiv: "pixiv",
  patreon: "patreon",
  instagram: "instagram",
  deviantart: "deviantart",
  reddit: "reddit",
  tumblr: "tumblr",
  weibo: "sinaweibo",
  bilibili: "bilibili",
  misskey: "misskey",
  mastodon: "mastodon",
  youtube: "youtube",
  artstation: "artstation",
  pinterest: "pinterest",
  tiktok: "tiktok",
  flickr: "flickr",
  discord: "discord",
  telegram: "telegram",
  github: "github",
  kofi: "kofi",
  "ko-fi": "kofi",
  subscribestar: "subscribestar",
  gumroad: "gumroad",
  twitch: "twitch",
  vimeo: "vimeo",
  soundcloud: "soundcloud",
  bandcamp: "bandcamp",
  vk: "vk",
  imgur: "imgur",
  giphy: "giphy",
  steam: "steam",
  unsplash: "unsplash",
  vsco: "vsco",
  "500px": "500px",
  behance: "behance",
  dribbble: "dribbble",
  threads: "threads",
};

const DASHBOARD_SLUGS = {
  twitter: "x",
  bluesky: "bluesky",
  patreon: "patreon",
  reddit: "reddit",
  youtube: "youtube",
  github: "github",
  discord: "discord",
  telegram: "telegram",
  mastodon: "mastodon",
  twitch: "twitch",
};

const TWOFA_DEFAULT_DOMAINS = {
  twitter: "x.com",
  bluesky: "bsky.app",
  pixiv: "pixiv.net",
  patreon: "patreon.com",
  instagram: "instagram.com",
  reddit: "reddit.com",
  tumblr: "tumblr.com",
  discord: "discord.com",
  github: "github.com",
  twitch: "twitch.tv",
  youtube: "youtube.com",
};

// Niche/NSFW extractors absent from major brand CDNs — resolve directly to bundled vectors without 404 noise.
const LOCAL_ONLY_SITES = new Set(["fanbox", "rule34", "danbooru", "gelbooru", "kemonoparty", "e621"]);

const MONOCHROME_SLUGS = new Set([
  "x",
  "twitter",
  "patreon",
  "tiktok",
  "github",
  "threads",
  "medium",
  "substack",
  "steam",
  "tumblr",
  "unsplash",
  "500px",
  "vsco",
  "notion",
]);

const BRAND_ICONS = {
  twitter: {
    color: "light-dark(#0f1419, #f5f5f5)",
    paths: [
      "M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17l-5.214-6.817L4.99 21.75H1.68l7.73-8.835L1.254 2.25H8.08l4.713 6.231zm-1.161 17.52h1.833L7.084 4.126H5.117z",
    ],
  },
  bluesky: {
    color: "#1185fe",
    paths: [
      "M12 10.8c-1.087-2.114-4.046-6.053-6.798-7.995C2.566.944 1.56 2.178 1.904 4.845c.338 2.59 2.036 8.536 2.65 10.428.318.966.974 1.488 1.83 1.505 1.637.034 3.327-.587 4.616-1.503 1.289.916 2.979 1.537 4.616 1.503.856-.017 1.512-.539 1.83-1.505.614-1.892 2.312-7.838 2.65-10.428.344-2.667-.662-3.901-3.298-2.04C16.046 4.747 13.087 8.686 12 10.8Z",
    ],
  },
  pixiv: {
    color: "#0096fa",
    paths: [
      "M4.94 0A4.953 4.953 0 0 0 0 4.94v14.12A4.953 4.953 0 0 0 4.94 24h14.12A4.953 4.953 0 0 0 24 19.06c-.014 1.355 0-14.12 0-14.12A4.953 4.953 0 0 0 19.06 0Zm1.783 5.465h.904a.37.37 0 0 1 .31.17l.752 1.17a6.172 6.172 0 0 1 10.01 4.834 6.172 6.172 0 0 1-9.394 5.265v2.016a.37.37 0 0 1-.37.367H6.724a.37.37 0 0 1-.37-.367V5.834a.37.37 0 0 1 .37-.37m5.804 2.951a3.222 3.222 0 1 0-.002 6.443 3.222 3.222 0 0 0 .002-6.443",
    ],
  },
  fanbox: {
    color: "#f5c518",
    markup:
      '<path fill="currentColor" fill-opacity="0.22" d="M12 2.4 20.5 6.65v10.7L12 21.6l-8.5-4.25V6.65z"/><path fill="currentColor" d="M12 1.8 2.4 6.6v10.8L12 22.2l9.6-4.8V6.6L12 1.8Zm0 2.02 6.9 3.45L12 10.72 5.1 7.27 12 3.82ZM4.2 8.84l6.9 3.45v7.48l-6.9-3.45V8.84Zm15.6 0v7.48l-6.9 3.45v-7.48l6.9-3.45Z"/>',
  },
  patreon: {
    color: "light-dark(#0f1419, #f5f5f5)",
    paths: [
      "M22.957 7.21c-.004-3.064-2.391-5.576-5.191-6.482c-3.478-1.125-8.064-.962-11.384.604C2.357 3.231 1.093 7.391 1.046 11.54c-.039 3.411.302 12.396 5.369 12.46c3.765.047 4.326-4.804 6.068-7.141c1.24-1.662 2.836-2.132 4.801-2.618c3.376-.836 5.678-3.501 5.673-7.031",
    ],
  },
  rule34: {
    color: "#74cf6c",
    markup:
      '<rect x="2.5" y="2.5" width="19" height="19" rx="4.5" fill="currentColor" fill-opacity="0.16" stroke="currentColor" stroke-width="1.8"/><path d="M6.2 8.3h3.2a1.65 1.65 0 0 1 0 3.3H7.4m2 0a1.85 1.85 0 0 1 0 3.7H6.2M16.4 15.6V8.3l-3.7 5.2h4.7" fill="none" stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"/>',
  },
  instagram: {
    color: "#e4405f",
    paths: [
      "M12 2.163c3.204 0 3.584.012 4.85.07 3.252.148 4.771 1.691 4.919 4.919.058 1.265.069 1.645.069 4.849 0 3.205-.012 3.584-.069 4.849-.149 3.225-1.664 4.771-4.919 4.919-1.266.058-1.644.07-4.85.07-3.204 0-3.584-.012-4.849-.07-3.26-.149-4.771-1.699-4.919-4.92-.058-1.265-.07-1.644-.07-4.849 0-3.204.013-3.583.07-4.849.149-3.227 1.664-4.771 4.919-4.919 1.266-.057 1.645-.069 4.849-.069zm0-2.163c-3.259 0-3.667.014-4.947.072-4.358.2-6.78 2.618-6.98 6.98-.059 1.281-.073 1.689-.073 4.948 0 3.259.014 3.668.072 4.948.2 4.358 2.618 6.78 6.98 6.98 1.281.058 1.689.072 4.948.072 3.259 0 3.668-.014 4.948-.072 4.354-.2 6.782-2.618 6.979-6.98.059-1.28.073-1.689.073-4.948 0-3.259-.014-3.667-.072-4.947-.196-4.354-2.617-6.78-6.979-6.98-1.281-.059-1.69-.073-4.949-.073zm0 5.838c-3.403 0-6.162 2.759-6.162 6.162s2.759 6.163 6.162 6.163 6.162-2.759 6.162-6.163c0-3.403-2.759-6.162-6.162-6.162zm0 10.162c-2.209 0-4-1.79-4-4 0-2.209 1.791-4 4-4s4 1.791 4 4c0 2.21-1.791 4-4 4zm6.406-11.845c-.796 0-1.441.645-1.441 1.44s.645 1.44 1.441 1.44c.795 0 1.439-.645 1.439-1.44s-.644-1.44-1.439-1.44z",
    ],
  },
  deviantart: {
    color: "#05cc47",
    paths: [
      "M19.207 4.794l.23-.43V0H15.07l-.436.44-2.058 3.925-.646.436H4.58v5.993h4.04l.36.436-4.175 7.98-.24.43V24H8.93l.436-.44 2.07-3.925.644-.436h7.35v-5.993h-4.05l-.36-.438 4.186-7.977z",
    ],
  },
  reddit: {
    color: "#ff4500",
    paths: [
      "M12 0A12 12 0 0 0 0 12a12 12 0 0 0 12 12 12 12 0 0 0 12-12A12 12 0 0 0 12 0zm5.01 4.744c.688 0 1.25.561 1.25 1.249a1.25 1.25 0 0 1-2.498.056l-2.597-.547-.8 3.747c1.824.07 3.48.632 4.674 1.488.308-.215.73-.243 1.07-.06a1.25 1.25 0 0 1 .59 1.655c-.192.383-.585.626-1.01.626-.145 0-.29-.026-.43-.078a9.428 9.428 0 0 1-.345 3.097c-1.396 1.455-3.73 2.336-6.386 2.336-2.656 0-4.99-.881-6.386-2.336a9.404 9.404 0 0 1-.345-3.097 1.242 1.242 0 0 1-.43.078c-.425 0-.818-.243-1.01-.626a1.25 1.25 0 0 1 .59-1.655c.34-.183.762-.155 1.07.06 1.194-.856 2.85-1.418 4.674-1.488l.8-3.747 2.597.547a1.248 1.248 0 0 1 1.248-1.249zm-9.31 7.228a1.562 1.562 0 1 0-.001 3.125 1.562 1.562 0 0 0 0-3.125zm7.382 5.097c-.365.365-1.025.545-2.072.545-1.047 0-1.707-.18-2.072-.545a.312.312 0 0 1 0-.441.312.312 0 0 1 .441 0c.231.231.758.384 1.631.384.873 0 1.4-.153 1.631-.384a.312.312 0 0 1 .441 0 .312.312 0 0 1 0 .441zm-.702-3.535a1.562 1.562 0 1 0 0-3.124 1.562 1.562 0 0 0 0 3.124z",
    ],
  },
  tumblr: {
    color: "light-dark(#36465d, #6ba4e8)",
    paths: [
      "M14.563 24c-1.375 0-2.5-.313-3.375-.938-.875-.625-1.5-1.5-1.875-2.625-.375-1.125-.563-2.625-.563-4.5V9.5H4v-4.5c1.125-.375 2.125-1 3-1.875.875-.875 1.5-1.875 1.875-3H13.5v5.875h5.375v4.5H13.5v6.5c0 .625.063 1.125.188 1.5.125.375.313.688.563.938.25.25.563.438.938.563.375.125.813.188 1.313.188.5 0 .938-.063 1.313-.188.375-.125.75-.313 1.125-.563l1.875 3.75c-.75.5-1.563.875-2.438 1.125-.875.25-1.813.375-2.813.375z",
    ],
  },
  weibo: {
    color: "#e6162d",
    paths: [
      "M10.842 20.14c-4.015.35-7.464-1.428-7.712-3.972-.25-2.544 2.766-4.945 6.782-5.295 4.014-.35 7.462 1.428 7.711 3.973.25 2.543-2.766 4.944-6.781 5.294zm-2.518-2.535c-.477 1.385-2.222 2.15-3.896 1.71-1.666-.438-2.482-1.93-2.003-3.315.476-1.393 2.228-2.157 3.895-1.716 1.673.435 2.49 1.93 2.004 3.32zm8.799-3.235c-.328.789-1.282 1.25-2.127 1.033-.849-.224-1.272-1.077-.936-1.895.326-.81 1.28-1.277 2.128-1.053.844.226 1.27 1.086.935 1.915zm1.536-5.836c-1.392-1.41-3.698-1.92-5.733-1.233-.242.08-.503-.049-.582-.29-.08-.242.05-.502.292-.582 2.372-.806 5.034-.191 6.764 1.567 1.737 1.765 2.176 4.385 1.083 6.643-.119.245-.411.344-.656.223-.245-.119-.344-.41-.223-.655.938-1.933.559-4.083-1.043-5.683zm-3.155-2.25c-1.002-1.015-2.657-1.38-4.12-.888-.174.057-.361-.036-.419-.21-.058-.173.036-.361.21-.418 1.758-.586 3.738-.137 4.965 1.106 1.234 1.252 1.545 3.125.772 4.743-.086.182-.303.256-.486.17-.183-.085-.257-.302-.17-.485.643-1.353.385-2.888-.564-3.823zm-6.275 6.075c-.218.153-.516.1-.67-.116-.398-.558-1.274-.82-1.968-.584-.693.235-1.066.885-.668 1.442.399.557 1.275.82 1.969.585.344-.117.712.067.828.411.116.345-.067.713-.412.829-1.042.353-2.36-.038-2.957-.872-.596-.835-.16-1.979.882-2.333 1.041-.354 2.358.038 2.956.873.153.218.1.516-.116.67z",
    ],
  },
  bilibili: {
    color: "#00a1d6",
    paths: [
      "M17.813 4.653h.854c1.51.054 2.72 1.303 2.72 2.824v8.118c0 1.521-1.21 2.77-2.72 2.824H5.333c-1.51-.054-2.72-1.303-2.72-2.824V7.477c0-1.521 1.21-2.77 2.72-2.824h.854L7.84 2.914a1.234 1.234 0 0 1 1.745 0c.482.482.482 1.263 0 1.745l-1.772 1.772h5.374L11.415 4.658a1.234 1.234 0 0 1 0-1.745 1.234 1.234 0 0 1 1.745 0l1.773 1.773zM7.5 10.533a1.5 1.5 0 0 0-1.5 1.5 1.5 1.5 0 0 0 1.5 1.5 1.5 1.5 0 0 0 1.5-1.5 1.5 1.5 0 0 0-1.5-1.5zm9 0a1.5 1.5 0 0 0-1.5 1.5 1.5 1.5 0 0 0 1.5 1.5 1.5 1.5 0 0 0 1.5-1.5 1.5 1.5 0 0 0-1.5-1.5z",
    ],
  },
  misskey: {
    color: "#86b300",
    paths: [
      "M12 0C5.373 0 0 5.373 0 12s5.373 12 12 12 12-5.373 12-12S18.627 0 12 0zm3.375 5.25c.621 0 1.125.504 1.125 1.125v1.5c0 .621-.504 1.125-1.125 1.125h-1.5c-.621 0-1.125-.504-1.125-1.125v-1.5c0-.621.504-1.125 1.125-1.125zm-6 0c.621 0 1.125.504 1.125 1.125v11.25c0 .621-.504 1.125-1.125 1.125h-1.5c-.621 0-1.125-.504-1.125-1.125V6.375c0-.621.504-1.125 1.125-1.125zm9.375 5.25c.621 0 1.125.504 1.125 1.125v1.5c0 .621-.504 1.125-1.125 1.125h-4.5c-.621 0-1.125-.504-1.125-1.125v-1.5c0-.621.504-1.125 1.125-1.125z",
    ],
  },
  mastodon: {
    color: "#6364ff",
    paths: [
      "M23.268 5.313c-.35-2.578-2.61-2.999-5.25-3.025C15.57 2.248 12.99 2 12 2c-1.01 0-3.59.248-6.018.288-2.64.026-4.9.447-5.25 3.025C.42 7.276 0 9.774 0 12.285c0 2.585.34 5.16 1.05 7.155.43 1.205 1.7 2.455 3.99 2.565 2.37.11 4.54-.04 5.16-.31.39-.17.68-.42.92-.72-1.39-.42-2.73-1.07-3.99-1.92-1.26-.85-2.29-1.89-3.05-3.11-.84-1.35-1.37-2.88-1.55-4.49-.1-.9-.13-1.81-.1-2.71.03-.89.17-1.78.43-2.65.65-2.22 2.3-3.05 4.58-3.23 2.1-.17 4.2-.31 6.3-.31 2.1 0 4.2.14 6.3.31 2.28.18 3.93 1.01 4.58 3.23.26.87.4 1.76.43 2.65.03.9 0 1.81-.1 2.71-.18 1.61-.71 3.14-1.55 4.49-.76 1.22-1.79 2.26-3.05 3.11-1.26.85-2.6 1.5-3.99 1.92.24.3.53.55.92.72.62.27 2.79.42 5.16.31 2.29-.11 3.56-1.36 3.99-2.565.71-1.995 1.05-4.57 1.05-7.155 0-2.511-.42-5.009-1.218-6.972zM15.2 8.783v6.784h-2.12V8.783c0-1.09-.44-1.63-1.32-1.63-.98 0-1.47.54-1.47 1.63v3.74h-2.1V8.783c0-1.09-.44-1.63-1.32-1.63-.98 0-1.47.54-1.47 1.63v6.52c0 1.09.49 1.63 1.47 1.63 1.47 0 2.45-.73 2.94-2.18h.49c.49 1.45 1.47 2.18 2.94 2.18.98 0 1.47-.54 1.47-1.63v-6.52c0-1.09-.49-1.63-1.47-1.63-.88 0-1.32.54-1.32 1.63z",
    ],
  },
  youtube: {
    color: "#ff0000",
    paths: [
      "M23.498 6.186a3.016 3.016 0 0 0-2.122-2.136C19.505 3.545 12 3.545 12 3.545s-7.505 0-9.377.505A3.017 3.017 0 0 0 .502 6.186C0 8.07 0 12 0 12s0 3.93.502 5.814a3.016 3.016 0 0 0 2.122 2.136c1.871.505 9.376.505 9.376.505s7.505 0 9.377-.505a3.015 3.015 0 0 0 2.122-2.136C24 15.93 24 12 24 12s0-3.93-.502-5.814zM9.545 15.568V8.432L15.818 12l-6.273 3.568z",
    ],
  },
  artstation: {
    color: "#13aff0",
    paths: [
      "M0 17.723l2.03-3.512h5.312l2.031 3.512H0zM19.345 3.545H9.688l3.656 6.326h9.657l-3.656-6.326zM4.655 20.455l3.656-6.326h11.035l-3.656 6.326H4.655z",
    ],
  },
  pinterest: {
    color: "#e60023",
    paths: [
      "M12 0C5.373 0 0 5.372 0 12c0 5.084 3.163 9.426 7.627 11.174-.105-.949-.2-2.405.042-3.441.218-.937 1.407-5.965 1.407-5.965s-.359-.719-.359-1.782c0-1.668.967-2.914 2.171-2.914 1.023 0 1.518.769 1.518 1.69 0 1.029-.655 2.568-.994 3.995-.283 1.194.599 2.169 1.777 2.169 2.133 0 3.772-2.249 3.772-5.495 0-2.873-2.064-4.882-5.012-4.882-3.414 0-5.418 2.561-5.418 5.207 0 1.031.397 2.138.893 2.738.098.119.112.224.083.345-.09.375-.292 1.199-.334 1.363-.053.225-.172.271-.399.165-1.49-.69-2.425-2.875-2.425-4.629 0-3.77 2.74-7.234 7.902-7.234 4.156 0 7.385 2.964 7.385 6.923 0 4.135-2.607 7.462-6.223 7.462-1.214 0-2.35-.631-2.739-1.375l-.746 2.848c-.269 1.045-1.004 2.352-1.498 3.146C9.57 23.812 10.763 24 12 24c6.627 0 12-5.373 12-12 0-6.628-5.373-12-12-12z",
    ],
  },
  tiktok: {
    color: "light-dark(#111111, #f5f5f5)",
    paths: [
      "M12.525.02c1.31-.02 2.61-.01 3.91-.02.08 1.53.63 3.09 1.75 4.17 1.12 1.11 2.7 1.62 4.24 1.79v4.03c-1.44-.05-2.89-.35-4.2-.97-.57-.26-1.1-.59-1.62-.93-.01 2.92.01 5.84-.02 8.75-.08 1.4-.54 2.79-1.35 3.94-1.31 1.92-3.58 3.17-5.91 3.21-1.43.08-2.86-.31-4.08-1.03-2.02-1.19-3.44-3.37-3.65-5.71-.02-.5-.03-1-.01-1.5.18-1.92 1.12-3.72 2.58-4.96 1.66-1.44 3.98-2.13 6.15-1.72.02 1.48-.04 2.96-.04 4.44-.99-.32-2.15-.23-3.02.37-.63.42-1.11 1.04-1.36 1.75-.21.51-.15 1.07-.14 1.61.24 1.64 1.82 3.02 3.5 2.87 1.12-.01 2.19-.66 2.77-1.61.19-.33.4-.67.41-1.06.1-1.79.06-3.57.07-5.36.01-4.03-.01-8.05.02-12.07z",
    ],
  },
  flickr: {
    color: "#ff0084",
    markup: '<circle cx="6.2" cy="12" r="5" fill="#0063dc"/><circle cx="17.8" cy="12" r="5" fill="#ff0084"/>',
  },
  discord: {
    color: "#5865f2",
    paths: [
      "M20.317 4.37a19.791 19.791 0 0 0-4.885-1.515.074.074 0 0 0-.079.037c-.21.375-.444.864-.608 1.25a18.27 18.27 0 0 0-5.487 0 12.64 12.64 0 0 0-.617-1.25.077.077 0 0 0-.079-.037A19.736 19.736 0 0 0 3.677 4.37a.07.07 0 0 0-.032.027C.533 9.046-.32 13.58.099 18.057a.082.082 0 0 0 .031.057 19.9 19.9 0 0 0 5.993 3.03.078.078 0 0 0 .084-.028c.462-.63.874-1.295 1.226-1.994.021-.041.001-.09-.041-.106a13.107 13.107 0 0 1-1.872-.892.077.077 0 0 1-.008-.128 10.2 10.2 0 0 0 .372-.292.074.074 0 0 1 .077-.01c3.927 1.793 8.18 1.793 12.061 0a.074.074 0 0 1 .078.01c.12.098.246.198.373.292a.077.077 0 0 1-.006.127 12.299 12.299 0 0 1-1.873.892.077.077 0 0 0-.041.107c.36.698.772 1.362 1.225 1.993a.076.076 0 0 0 .084.028 19.839 19.839 0 0 0 6.002-3.03.077.077 0 0 0 .032-.054c.5-5.177-.838-9.674-3.549-13.66a.061.061 0 0 0-.031-.028zM8.02 15.33c-1.183 0-2.157-1.085-2.157-2.419 0-1.333.956-2.419 2.157-2.419 1.21 0 2.176 1.096 2.157 2.42 0 1.333-.956 2.418-2.157 2.418zm7.975 0c-1.183 0-2.157-1.085-2.157-2.419 0-1.333.955-2.419 2.157-2.419 1.21 0 2.176 1.096 2.157 2.42 0 1.333-.946 2.418-2.157 2.418z",
    ],
  },
  telegram: {
    color: "#26a5e4",
    paths: [
      "M11.944 0A12 12 0 0 0 0 12a12 12 0 0 0 12 12 12 12 0 0 0 12-12A12 12 0 0 0 12 0a12 12 0 0 0-.056 0zm4.962 7.224c.1-.002.321.023.465.14a.506.506 0 0 1 .171.325c.016.093.036.306.02.472-.18 1.898-.962 6.502-1.36 8.627-.168.9-.499 1.201-.82 1.23-.696.065-1.225-.46-1.9-.902-1.056-.693-1.653-1.124-2.678-1.8-1.185-.78-.417-1.21.258-1.91.177-.184 3.247-2.977 3.307-3.23.007-.032.014-.15-.056-.212s-.174-.041-.249-.024c-.106.024-1.793 1.14-5.061 3.345-.48.33-.913.49-1.302.48-.428-.008-1.252-.241-1.865-.44-.752-.245-1.349-.374-1.297-.789.027-.216.325-.437.893-.663 3.498-1.524 5.83-2.529 6.998-3.014 3.332-1.386 4.025-1.627 4.476-1.635z",
    ],
  },
  github: {
    color: "light-dark(#181717, #f0f6fc)",
    paths: [
      "M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12",
    ],
  },
  danbooru: {
    color: "#0075f8",
    markup:
      '<rect x="3" y="3" width="8" height="8" rx="1.8" fill="currentColor"/><rect x="13" y="3" width="8" height="5.5" rx="1.6" fill="currentColor" fill-opacity="0.72"/><rect x="13" y="10.5" width="8" height="10.5" rx="1.8" fill="currentColor" fill-opacity="0.9"/><rect x="3" y="13" width="8" height="8" rx="1.8" fill="currentColor" fill-opacity="0.58"/>',
  },
  gelbooru: {
    color: "#006ffa",
    markup:
      '<rect x="2.5" y="2.5" width="19" height="19" rx="5" fill="currentColor" fill-opacity="0.18" stroke="currentColor" stroke-width="1.8"/><path d="M15.8 9.2a4.6 4.6 0 1 0 .6 5.2H12" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/><circle cx="15.8" cy="14.4" r="1.15" fill="currentColor"/>',
  },
  kemonoparty: {
    color: "#f08030",
    markup:
      '<circle cx="7.2" cy="7.5" r="2.1" fill="currentColor"/><circle cx="12" cy="5.6" r="2.1" fill="currentColor"/><circle cx="16.8" cy="7.5" r="2.1" fill="currentColor"/><path fill="currentColor" d="M12 10.2c-3.4 0-5.8 2.4-5.8 5.4 0 2.1 1.6 3.6 3.7 3.6 1 0 1.5-.35 2.1-.35s1.1.35 2.1.35c2.1 0 3.7-1.5 3.7-3.6 0-3-2.4-5.4-5.8-5.4Z"/>',
  },
  e621: {
    color: "#fcb827",
    markup:
      '<path fill="currentColor" fill-opacity="0.2" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" d="M12 2.2 20.5 7v10L12 21.8 3.5 17V7z"/><path d="M9.4 9.5a2.6 2.6 0 1 0 4.9 1.2c0-1.6-1.2-2.7-2.6-2.7-1.6 0-2.8 1.3-2.8 3.1v1.4c0 1.7 1.2 2.9 2.9 2.9 1.2 0 2.1-.5 2.6-1.3" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/>',
  },
};

const failedUrlCache = new Set();
const adaptiveTiles = new Set();
let themeWatcherInstalled = false;

function ensureThemeWatcher() {
  if (themeWatcherInstalled) return;
  themeWatcherInstalled = true;
  const refreshAll = () => {
    for (const entry of [...adaptiveTiles]) {
      if (!document.contains(entry.tile)) {
        adaptiveTiles.delete(entry);
        continue;
      }
      entry.render();
    }
  };
  window.addEventListener("gdl-theme-change", refreshAll);
  try {
    const mq = window.matchMedia?.("(prefers-color-scheme: dark)");
    mq?.addEventListener?.("change", refreshAll);
  } catch {
    // Ignore unsupported matchMedia listeners
  }
}

export function isDarkThemeActive() {
  const cs = (document.documentElement?.style?.colorScheme || "").trim();
  if (cs === "dark") return true;
  if (cs === "light") return false;
  try {
    return Boolean(window.matchMedia?.("(prefers-color-scheme: dark)")?.matches);
  } catch {
    return true;
  }
}

export function resolveSiteBrandKey(siteKey) {
  const raw = String(siteKey || "").trim().toLowerCase();
  if (!raw) return "";
  return SITE_ALIASES[raw] || raw;
}

export function getSiteBrandColor(siteKey) {
  const key = resolveSiteBrandKey(siteKey);
  return BRAND_ICONS[key]?.color || "";
}

function cleanSlug(raw) {
  return String(raw || "")
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9._-]/g, "");
}

export function defaultSlugForProvider(siteKey, provider = "auto", domains = []) {
  const key = resolveSiteBrandKey(siteKey);
  const prov = String(provider || "auto").trim().toLowerCase();
  const domainList = Array.isArray(domains) && domains.length ? domains : SITE_DOMAINS[key] || SITE_DOMAINS[siteKey] || [];
  if (prov === "2fa.directory") {
    return TWOFA_DEFAULT_DOMAINS[key] || domainList[0] || (key ? `${key}.com` : "");
  }
  if (prov === "dashboardicons") {
    return DASHBOARD_SLUGS[key] || SIMPLE_ICONS_SLUGS[key] || key;
  }
  if (prov === "selfh.st") {
    return SIMPLE_ICONS_SLUGS[key] || key;
  }
  return SIMPLE_ICONS_SLUGS[key] || key;
}

function addJsDelivrVariantUrls(list, baseUrl, slug, effectiveVariant, isExplicitVariant, providerName) {
  const enc = encodeURIComponent(slug);
  if (isExplicitVariant && (effectiveVariant === "light" || effectiveVariant === "dark")) {
    list.push({ url: `${baseUrl}${enc}-${effectiveVariant}.svg`, filter: "", provider: providerName, adaptive: false });
    list.push({ url: `${baseUrl}${enc}.svg`, filter: "", provider: providerName, adaptive: false });
  } else if (effectiveVariant === "light" || effectiveVariant === "dark") {
    if (MONOCHROME_SLUGS.has(slug)) {
      list.push({ url: `${baseUrl}${enc}-${effectiveVariant}.svg`, filter: "", provider: providerName, adaptive: true });
    }
    list.push({ url: `${baseUrl}${enc}.svg`, filter: "", provider: providerName, adaptive: true });
  } else {
    list.push({ url: `${baseUrl}${enc}.svg`, filter: "", provider: providerName, adaptive: false });
  }
}

export function buildIconCandidates(siteKey, iconConfig = null, { domains = [], isDark = isDarkThemeActive() } = {}) {
  const key = resolveSiteBrandKey(siteKey);
  const cfg = iconConfig && typeof iconConfig === "object" ? iconConfig : {};
  const provider = String(cfg.provider || "auto").trim().toLowerCase() || "auto";
  const variant = String(cfg.variant || "auto").trim().toLowerCase() || "auto";
  const customSlug = cleanSlug(cfg.slug);
  const adaptive = variant === "auto";
  const effectiveVariant = variant === "auto" ? (isDark ? "light" : "dark") : variant;

  if (provider === "upload" && cfg.file) {
    return [
      {
        url: `/api/site-icons/file/${encodeURIComponent(cfg.file)}`,
        filter: "",
        provider: "upload",
        adaptive: false,
      },
    ];
  }

  const candidates = [];

  if (provider === "simple-icons") {
    const slug = customSlug || defaultSlugForProvider(siteKey, "simple-icons", domains);
    if (!slug) return candidates;
    const enc = encodeURIComponent(slug);
    let colorSuffix = "";
    if (variant === "light") colorSuffix = "/f5f5f5";
    else if (variant === "dark") colorSuffix = "/1a1a1a";
    else if (variant === "auto" && MONOCHROME_SLUGS.has(slug)) colorSuffix = isDark ? "/f5f5f5" : "/1a1a1a";
    candidates.push({
      url: `https://cdn.simpleicons.org/${enc}${colorSuffix}`,
      filter: "",
      provider: "simple-icons",
      adaptive: adaptive && MONOCHROME_SLUGS.has(slug),
    });
    return candidates;
  }

  if (provider === "selfh.st") {
    const slug = customSlug || defaultSlugForProvider(siteKey, "selfh.st", domains);
    if (!slug) return candidates;
    addJsDelivrVariantUrls(
      candidates,
      "https://cdn.jsdelivr.net/gh/selfhst/icons@main/svg/",
      slug,
      effectiveVariant,
      !adaptive,
      "selfh.st"
    );
    return candidates;
  }

  if (provider === "dashboardicons") {
    const slug = customSlug || defaultSlugForProvider(siteKey, "dashboardicons", domains);
    if (!slug) return candidates;
    addJsDelivrVariantUrls(
      candidates,
      "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons@main/svg/",
      slug,
      effectiveVariant,
      !adaptive,
      "dashboardicons"
    );
    return candidates;
  }

  if (provider === "2fa.directory") {
    const domain = customSlug || defaultSlugForProvider(siteKey, "2fa.directory", domains);
    if (!domain) return candidates;
    const bucket = encodeURIComponent(domain[0] || "a");
    const encDom = encodeURIComponent(domain);
    let filter = "";
    if (variant === "light") filter = "brightness(0) invert(1)";
    else if (variant === "dark") filter = "brightness(0)";
    else if (adaptive && MONOCHROME_SLUGS.has(key)) filter = isDark ? "brightness(0) invert(1)" : "brightness(0)";
    for (const ext of ["svg", "png"]) {
      candidates.push({
        url: `https://cdn.jsdelivr.net/gh/2factorauth/twofactorauth@master/img/${bucket}/${encDom}.${ext}`,
        filter,
        provider: "2fa.directory",
        adaptive: adaptive && MONOCHROME_SLUGS.has(key),
      });
    }
    return candidates;
  }

  // Auto cascade (skip CDN calls for niche/local-only extractors unless user overrode slug)
  if (!customSlug && LOCAL_ONLY_SITES.has(key)) {
    return [];
  }

  const siSlug = customSlug || defaultSlugForProvider(siteKey, "simple-icons", domains);
  if (siSlug) {
    let colorSuffix = "";
    if (variant === "light") colorSuffix = "/f5f5f5";
    else if (variant === "dark") colorSuffix = "/1a1a1a";
    else if (variant === "auto" && MONOCHROME_SLUGS.has(siSlug)) colorSuffix = isDark ? "/f5f5f5" : "/1a1a1a";
    candidates.push({
      url: `https://cdn.simpleicons.org/${encodeURIComponent(siSlug)}${colorSuffix}`,
      filter: "",
      provider: "simple-icons",
      adaptive: adaptive && MONOCHROME_SLUGS.has(siSlug),
    });
  }

  const selfSlug = customSlug || defaultSlugForProvider(siteKey, "selfh.st", domains);
  if (selfSlug) {
    addJsDelivrVariantUrls(
      candidates,
      "https://cdn.jsdelivr.net/gh/selfhst/icons@main/svg/",
      selfSlug,
      effectiveVariant,
      !adaptive,
      "selfh.st"
    );
  }

  const dashSlug = customSlug || defaultSlugForProvider(siteKey, "dashboardicons", domains);
  if (dashSlug) {
    addJsDelivrVariantUrls(
      candidates,
      "https://cdn.jsdelivr.net/gh/homarr-labs/dashboard-icons@main/svg/",
      dashSlug,
      effectiveVariant,
      !adaptive,
      "dashboardicons"
    );
  }

  return candidates;
}

export function siteBrandIcon(siteKey, size = 20, className = "site-brand-svg") {
  const key = resolveSiteBrandKey(siteKey);
  const spec = BRAND_ICONS[key];
  if (!spec) {
    return icon("globe", size, className);
  }
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("fill", spec.markup ? "none" : "currentColor");
  svg.setAttribute("aria-hidden", "true");
  if (className) svg.setAttribute("class", className);
  svg.style.color = spec.color;

  if (spec.markup) {
    svg.innerHTML = spec.markup;
  } else {
    svg.innerHTML = spec.paths.map((d) => `<path d="${d}"/>`).join("");
  }
  return svg;
}

export function siteIconTile(
  siteKey,
  { size = 20, className = "site-icon", iconConfig = null, domains = [], onStatus = null } = {}
) {
  const color = getSiteBrandColor(siteKey);
  const cfg = iconConfig && typeof iconConfig === "object" ? iconConfig : null;
  const variant = String(cfg?.variant || "auto").toLowerCase();
  const useNeutralFrame = cfg?.provider === "upload" || variant === "light" || variant === "dark";
  const tile = el("span", {
    class: `${className}${useNeutralFrame ? " has-custom-img" : ""}`,
    ...(!useNeutralFrame && color ? { style: { "--brand-color": color } } : {}),
  });

  const renderTile = () => {
    const rawCandidates = buildIconCandidates(siteKey, cfg, { domains, isDark: isDarkThemeActive() });
    const candidates = rawCandidates.filter((c) => !failedUrlCache.has(c.url));
    const wantsAdaptive = rawCandidates.some((c) => c.adaptive) || (!cfg?.provider && MONOCHROME_SLUGS.has(resolveSiteBrandKey(siteKey)));
    if (wantsAdaptive) {
      tile.dataset.themeAdaptive = "1";
    } else {
      delete tile.dataset.themeAdaptive;
    }

    if (!candidates.length) {
      const localSvg = siteBrandIcon(siteKey, size);
      tile.replaceChildren(localSvg);
      const hasBundled = Boolean(BRAND_ICONS[resolveSiteBrandKey(siteKey)]);
      onStatus?.(
        cfg && cfg.provider && cfg.provider !== "auto" && cfg.provider !== "upload"
          ? { ok: false, provider: "fallback", message: "未找到对应图标，已回退本地图标" }
          : { ok: true, provider: hasBundled ? "local" : "globe", message: hasBundled ? "使用本地矢量图标" : "使用默认图标" }
      );
      return;
    }

    let idx = 0;
    const img = el("img", {
      class: "site-brand-img",
      alt: "",
      "aria-hidden": "true",
      decoding: "async",
      referrerPolicy: "no-referrer",
      width: size,
      height: size,
    });

    const applyCandidate = (cand) => {
      img.style.filter = cand.filter || "";
      img.src = cand.url;
    };

    img.addEventListener("load", () => {
      const active = candidates[idx];
      if (!active) return;
      onStatus?.({
        ok: true,
        provider: active.provider,
        url: active.url,
        message: active.provider === "upload" ? "已使用自定义上传图标" : `来自 ${active.provider}`,
      });
    });

    img.addEventListener("error", () => {
      const failed = candidates[idx];
      if (failed && failed.provider !== "upload") {
        failedUrlCache.add(failed.url);
      }
      idx += 1;
      if (idx < candidates.length) {
        applyCandidate(candidates[idx]);
      } else {
        tile.replaceChildren(siteBrandIcon(siteKey, size));
        onStatus?.({
          ok: false,
          provider: "fallback",
          message:
            cfg?.provider === "upload"
              ? "自定义图标加载失败，已回退本地图标"
              : "提供商未收录该标识，已回退本地图标",
        });
      }
    });

    tile.replaceChildren(img);
    applyCandidate(candidates[0]);
  };

  renderTile();
  ensureThemeWatcher();
  adaptiveTiles.add({ tile, render: renderTile });
  return tile;
}
