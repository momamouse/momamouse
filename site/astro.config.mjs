// @ts-check
import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';

export default defineConfig({
  site: 'https://momamouse.mom',
  integrations: [
    starlight({
      title: 'Momamouse',
      description: 'A self-hosted companion for MyAnonamouse: search, one-click downloads, a dynamic seedbox IP pinger, stats and bonus store automation.',
      logo: { light: './src/assets/logo.svg', dark: './src/assets/logo-dark.svg', replacesTitle: true },
      favicon: '/favicon.svg',
      social: [{ icon: 'github', label: 'GitHub', href: 'https://github.com/momamouse/momamouse' }],
      editLink: { baseUrl: 'https://github.com/momamouse/momamouse/edit/main/site/' },
      customCss: ['@fontsource-variable/inter', './src/styles/theme.css'],
      lastUpdated: true,
      routeMiddleware: './src/routeData.ts',
      head: [
        { tag: 'meta', attrs: { property: 'og:image', content: 'https://momamouse.mom/images/overview-dark.webp' } },
        { tag: 'meta', attrs: { name: 'theme-color', content: '#065f46' } },
      ],
      sidebar: [
        { label: 'Getting started', items: [{ autogenerate: { directory: 'start' } }] },
        { label: 'Guides', items: [{ autogenerate: { directory: 'guides' } }] },
        { label: 'Reference', items: [{ autogenerate: { directory: 'reference' } }] },
      ],
    }),
  ],
});
