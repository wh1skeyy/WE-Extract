// @ts-check
import { defineConfig } from 'astro/config';
import starlight from '@astrojs/starlight';

export default defineConfig({
  site: 'https://wh1skeyy.github.io',
  base: '/WE-Extract',
  integrations: [
    starlight({
      title: 'WE-Extract',
      description: 'Local Wallpaper Engine video extractor with a small web GUI.',
      social: [
        {
          icon: 'github',
          label: 'GitHub',
          href: 'https://github.com/wh1skeyy/WE-Extract',
        },
      ],
      sidebar: [
        {
          label: 'Start Here',
          items: [
            { label: 'Overview', slug: '' },
            { label: 'Getting Started', slug: 'guides/getting-started' },
          ],
        },
        {
          label: 'Using WE-Extract',
          items: [
            { label: 'Extraction & Recording', slug: 'guides/extraction-and-recording' },
          ],
        },
        {
          label: 'Reference',
          items: [{ autogenerate: { directory: 'reference' } }],
        },
      ],
    }),
  ],
});
