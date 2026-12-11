/// <reference types="vite/client" />

/**
 * 本次**打包**的真实版本信息（由 `vite.config.ts` 的 `define` 注入，来源见其 `buildAppInfo()`）。
 *
 * ⚠️ 构建期常量：改了版本号必须**重新打包**才会变；`npm run dev` 下是启动时算出的值。
 * 侧栏左下角的版本展示统一读这里，**禁止再在模板里写死 `v1.0` 之类的字符串**。
 */
declare const __APP_VERSION__: {
  /** 发行版本号（如 `1.0.14`），来源：环境变量 > deploy/.env.example 的 VERSION > web/package.json */
  version: string
  /** 打包时的 git 短提交（工作区有未提交改动时带 `-dirty` 后缀） */
  commit: string
  /** 打包时刻（ISO8601） */
  buildTime: string
}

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
