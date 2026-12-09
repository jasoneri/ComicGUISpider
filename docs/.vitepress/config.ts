import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { loadEnv } from 'vite'
import {defineConfig} from 'vitepress';
import { markdownUrlReplacePlugin } from './plugins/markdown-url-replace';
import { createDocsUrlConfig } from './shared/urls';


const version = `v2.14.0-beta.2`
const docsRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const docsEnv = loadEnv('', docsRoot, '')
const { URLS, PLACEHOLDER_MAP } = createDocsUrlConfig(docsEnv)

// https://vitepress.dev/reference/site-config
// @ts-ignore
export default defineConfig({
    head: [
        ['meta', {property: 'og:site_name', content: 'ComicGUISpider'}],
        ['meta', {property: 'og:url', content: URLS.main('/')}],
    ],

    locales: {
        root: {
            label: '简体中文',
            lang: 'zh-CN',
            title: '主页',
            description: '鼠标点几点轻松下漫画',
            titleTemplate: 'CGS',
            themeConfig: {
                outline: {
                    level: 'deep',
                    label: '页面导航',
                },
                editLink: {
                    pattern: 'https://github.com/jasoneri/ComicGUISpider/edit/main/docs/:path',
                    text: '在 GitHub 上编辑此页',
                },
                docFooter: {
                    prev: '上一页',
                    next: '下一页',
                },
                returnToTopLabel: '回到顶部',
                sidebarMenuLabel: '菜单',
                darkModeSwitchLabel: '主题',
                lightModeSwitchTitle: '切换到浅色模式',
                darkModeSwitchTitle: '切换到深色模式',
                langMenuLabel: '多语言',
                nav: [
                    {text: "🎥视频使用指南", link: "https://www.veed.io/view/zh-CN/688ae765-2bfb-4deb-9495-32b24a273373?panel=comments"},
                    {text: "📦绿色包下载", link: "https://github.com/jasoneri/ComicGUISpider/releases/latest"},
                ],
                footer: {
                    message: `ComicGUISpider Released under the MIT License. (latest: ${version})`,
                    copyright: 'Copyright © 2024-present @jasoneri & ComicGUISpider Contributors',
                },
                sidebar: [
                    {
                        items: [
                            {
                                text: "🚀快速上手",
                                link: "/deploy/quick-start",
                            },
                            {
                                text: "mac部署",
                                link: "/deploy/mac-required-reading",
                            },
                            {
                                text: "🚨站点状态",
                                link: "/deploy/monitor",
                            }
                        ],
                    },
                    {
                        text: "配置说明",
                        items: [
                            {
                                text: "🔨主配置",
                                link: "/config",
                            }
                        ]
                    },
                    {
                        text: "功能说明",
                        items: [
                            {
                                text: "🎸主功能",
                                link: "/feat/",
                            },
                            {
                                text: "📋读剪贴板",
                                link: "/feat/clip",
                            },
                            {
                                text: "🔎聚合搜素",
                                link: "/feat/ags",
                            },
                            {
                                text: "🀄️CGSMid",
                                link: "/feat/mid",
                            },
                            {
                                text: "🖥️CGS Server",
                                link: "/feat/server",
                            }
                        ]
                    },
                    {
                        text: "Script",
                        items: [
                            {
                                text: "📢分离公告",
                                link: "/script",
                            }
                        ]
                    },
                    {
                        text: "FAQ",
                        items: [
                            {
                                text: "❓常见问题",
                                link: "/faq/",
                            },
                            {
                                text: "📒额外说明",
                                link: "/faq/extra",
                            },
                            {
                                text: "其他",
                                link: "/faq/other",
                            }
                        ],
                    },
                    {
                        text: "更新",
                        items: [
                            {
                                text: "🕑更新历史",
                                link: "/changelog/history",
                            }
                        ],
                    },
                    {
                        text: "开发者文档",
                        items: [
                            {
                                text: "贡献指南",
                                link: "/dev/contribute",
                            },
                            {
                                text: "✒️开发指南",
                                link: "/dev/index",
                            },
                            {
                                text: "国际化",
                                link: "/dev/i18n",
                            },
                            {
                                text: "🍖另类投喂/福利",
                                link: URLS.pages.rvFeed,
                            }
                        ]
                    }
                ],
            },
        },
        en: {
            label: 'English',
            lang: 'en',
            link: '/en/',
            title: 'Home',
            description: 'Download comics easily with just a few clicks',
            titleTemplate: 'CGS',
            themeConfig: {
                outline: {
                    level: 'deep',
                    label: 'On this page',
                },
                editLink: {
                    pattern: 'https://github.com/jasoneri/ComicGUISpider/edit/main/docs/:path',
                    text: 'Edit this page on GitHub',
                },
                docFooter: {
                    prev: 'Previous page',
                    next: 'Next page',
                },
                returnToTopLabel: 'Return to top',
                sidebarMenuLabel: 'Menu',
                darkModeSwitchLabel: 'Appearance',
                lightModeSwitchTitle: 'Switch to light theme',
                darkModeSwitchTitle: 'Switch to dark theme',
                langMenuLabel: 'Change language',
                nav: [
                    {text: "🎥Video Guide", link: "https://www.veed.io/view/zh-CN/688ae765-2bfb-4deb-9495-32b24a273373?panel=comments"},
                    {text: "📦Portable Package", link: "https://github.com/jasoneri/ComicGUISpider/releases/latest"},
                ],
                footer: {
                    message: `ComicGUISpider Released under the MIT License. (latest: ${version})`,
                    copyright: 'Copyright © 2024-present @jasoneri & ComicGUISpider Contributors',
                },
                sidebar: [
                    {
                        items: [
                            {
                                text: "🚀Quick Start",
                                link: "/en/deploy/quick-start",
                            },
                            {
                                text: "macOS Deploy",
                                link: "/en/deploy/mac-required-reading",
                            },
                            {
                                text: "🚨Site Status",
                                link: "/en/deploy/monitor",
                            }
                        ],
                    },
                    {
                        text: "Configuration",
                        items: [
                            {
                                text: "🔨Main Config",
                                link: "/en/config/",
                            }
                        ]
                    },
                    {
                        text: "Features",
                        items: [
                            {
                                text: "🎸Main Features",
                                link: "/en/feat/",
                            },
                            {
                                text: "📋Read clipboard",
                                link: "/en/feat/clip",
                            },
                            {
                                text: "🔎Aggregate Search",
                                link: "/en/feat/ags",
                            },
                            {
                                text: "🀄️CGSMid",
                                link: "/en/feat/mid",
                            },
                            {
                                text: "🖥️CGS Server",
                                link: "/en/feat/server",
                            }
                        ]
                    },
                    {
                        text: "Script",
                        items: [
                            {
                                text: "📢Separation Notice",
                                link: "/en/script/",
                            }
                        ]
                    },
                    {
                        text: "FAQ",
                        items: [
                            {
                                text: "❓FAQ",
                                link: "/en/faq/",
                            },
                            {
                                text: "📒Extra Notes",
                                link: "/en/faq/extra",
                            },
                            {
                                text: "Other",
                                link: "/en/faq/other",
                            }
                        ],
                    },
                    {
                        text: "Updates",
                        items: [
                            {
                                text: "🕑Changelog",
                                link: "/en/changelog/history",
                            }
                        ],
                    },
                    {
                        text: "Developer Docs",
                        items: [
                            {
                                text: "Contributing",
                                link: "/en/dev/contribute",
                            },
                            {
                                text: "✒️Dev Guide",
                                link: "/en/dev/index",
                            },
                            {
                                text: "i18n",
                                link: "/en/dev/i18n",
                            },
                            {
                                text: "🍖Support / Perks",
                                link: URLS.pages.rvFeed,
                            }
                        ]
                    }
                ],
            },
        },
    },

    vite: {
        plugins: [markdownUrlReplacePlugin(PLACEHOLDER_MAP)],
    },

    themeConfig: {
        // https://vitepress.dev/reference/default-theme-config
        logo: {
            dark: URLS.assets.logo,
            light: URLS.assets.logo,
        },
        search: {
            provider: 'local',
            options: {
                locales: {
                    root: {
                        translations: {
                            button: {
                                buttonText: '搜索文档',
                                buttonAriaLabel: '搜索文档',
                            },
                            modal: {
                                noResultsText: '无法找到相关结果',
                                resetButtonTitle: '清除查询条件',
                                footer: {
                                    selectText: '选择',
                                    navigateText: '切换',
                                    closeText: '关闭',
                                },
                            },
                        },
                    },
                    en: {
                        translations: {
                            button: {
                                buttonText: 'Search',
                                buttonAriaLabel: 'Search',
                            },
                            modal: {
                                noResultsText: 'No results for',
                                resetButtonTitle: 'Reset search',
                                footer: {
                                    selectText: 'to select',
                                    navigateText: 'to navigate',
                                    closeText: 'to close',
                                },
                            },
                        },
                    },
                },
            },
        },
        socialLinks: [
            {icon: {
                    svg: '<svg role="img" viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><title>GitHub</title><path d="M12 .297c-6.63 0-12 5.373-12 12 0 5.303 3.438 9.8 8.205 11.385.6.113.82-.258.82-.577 0-.285-.01-1.04-.015-2.04-3.338.724-4.042-1.61-4.042-1.61C4.422 18.07 3.633 17.7 3.633 17.7c-1.087-.744.084-.729.084-.729 1.205.084 1.838 1.236 1.838 1.236 1.07 1.835 2.809 1.305 3.495.998.108-.776.417-1.305.76-1.605-2.665-.3-5.466-1.332-5.466-5.93 0-1.31.465-2.38 1.235-3.22-.135-.303-.54-1.523.105-3.176 0 0 1.005-.322 3.3 1.23.96-.267 1.98-.399 3-.405 1.02.006 2.04.138 3 .405 2.28-1.552 3.285-1.23 3.285-1.23.645 1.653.24 2.873.12 3.176.765.84 1.23 1.91 1.23 3.22 0 4.61-2.805 5.625-5.475 5.92.42.36.81 1.096.81 2.22 0 1.606-.015 2.896-.015 3.286 0 .315.21.69.825.57C20.565 22.092 24 17.592 24 12.297c0-6.627-5.373-12-12-12"/></svg>'
                }, link: "https://github.com/jasoneri/ComicGUISpider"},
            {
                icon: {
                    svg: '<svg role="img" viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><title>QQ</title><path d="M21.395 15.035a40 40 0 0 0-.803-2.264l-1.079-2.695c.001-.032.014-.562.014-.836C19.526 4.632 17.351 0 12 0S4.474 4.632 4.474 9.241c0 .274.013.804.014.836l-1.08 2.695a39 39 0 0 0-.802 2.264c-1.021 3.283-.69 4.643-.438 4.673.54.065 2.103-2.472 2.103-2.472 0 1.469.756 3.387 2.394 4.771-.612.188-1.363.479-1.845.835-.434.32-.379.646-.301.778.343.578 5.883.369 7.482.189 1.6.18 7.14.389 7.483-.189.078-.132.132-.458-.301-.778-.483-.356-1.233-.646-1.846-.836 1.637-1.384 2.393-3.302 2.393-4.771 0 0 1.563 2.537 2.103 2.472.251-.03.581-1.39-.438-4.673"/></svg>'
                },
                link: "https://qm.qq.com/q/T2SONVQmiW"
            },
            {
                icon: {
                    svg: '<svg role="img" viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><title>Discord</title><path d="M20.317 4.3698a19.7913 19.7913 0 00-4.8851-1.5152.0741.0741 0 00-.0785.0371c-.211.3753-.4447.8648-.6083 1.2495-1.8447-.2762-3.68-.2762-5.4868 0-.1636-.3933-.4058-.8742-.6177-1.2495a.077.077 0 00-.0785-.037 19.7363 19.7363 0 00-4.8852 1.515.0699.0699 0 00-.0321.0277C.5334 9.0458-.319 13.5799.0992 18.0578a.0824.0824 0 00.0312.0561c2.0528 1.5076 4.0413 2.4228 5.9929 3.0294a.0777.0777 0 00.0842-.0276c.4616-.6304.8731-1.2952 1.226-1.9942a.076.076 0 00-.0416-.1057c-.6528-.2476-1.2743-.5495-1.8722-.8923a.077.077 0 01-.0076-.1277c.1258-.0943.2517-.1923.3718-.2914a.0743.0743 0 01.0776-.0105c3.9278 1.7933 8.18 1.7933 12.0614 0a.0739.0739 0 01.0785.0095c.1202.099.246.1981.3728.2924a.077.077 0 01-.0066.1276 12.2986 12.2986 0 01-1.873.8914.0766.0766 0 00-.0407.1067c.3604.698.7719 1.3628 1.225 1.9932a.076.076 0 00.0842.0286c1.961-.6067 3.9495-1.5219 6.0023-3.0294a.077.077 0 00.0313-.0552c.5004-5.177-.8382-9.6739-3.5485-13.6604a.061.061 0 00-.0312-.0286zM8.02 15.3312c-1.1825 0-2.1569-1.0857-2.1569-2.419 0-1.3332.9555-2.4189 2.157-2.4189 1.2108 0 2.1757 1.0952 2.1568 2.419 0 1.3332-.9555 2.4189-2.1569 2.4189zm7.9748 0c-1.1825 0-2.1569-1.0857-2.1569-2.419 0-1.3332.9554-2.4189 2.1569-2.4189 1.2108 0 2.1757 1.0952 2.1568 2.419 0 1.3332-.946 2.4189-2.1568 2.4189Z"/></svg>'
                },
                link: "https://discord.gg/BRx5xPpEYe"
            },
        ],
    },
});
