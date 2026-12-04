/// <reference types="vite/client" />

declare module '*.vue' {
  import type { DefineComponent } from 'vue'
  const component: DefineComponent<object, object, unknown>
  export default component
}

declare module 'vue-grid-layout' {
  import type { DefineComponent } from 'vue'
  export const GridLayout: DefineComponent<Record<string, unknown>, Record<string, unknown>, unknown>
  export const GridItem: DefineComponent<Record<string, unknown>, Record<string, unknown>, unknown>
}
