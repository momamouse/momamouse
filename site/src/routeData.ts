import { defineRouteMiddleware } from '@astrojs/starlight/route-data';

// The home page title already has the name in it, so skip the " | Momamouse" suffix there
export const onRequest = defineRouteMiddleware((context) => {
  const route = context.locals.starlightRoute;
  if (route.entry.data.template !== 'splash') return;
  const title = route.head.find((tag) => tag.tag === 'title');
  if (title) title.content = route.entry.data.title;
});
