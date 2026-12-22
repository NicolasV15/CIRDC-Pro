/// Build-time configuration read by the reader site.
interface ImportMetaEnv{readonly VITE_GITHUB_REPO?:string}
interface ImportMeta{readonly env?:ImportMetaEnv}
