import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';
import {themeAssets} from './themeAssets.ts';
export default defineConfig({
 plugins:[react(),themeAssets()],
 build:{
  outDir:'../src/siftra/web/static',
  emptyOutDir:true,
  assetsInlineLimit:(filePath)=>/\.(woff2?|ttf|otf|eot)$/i.test(filePath)?false:undefined,
  rolldownOptions:{output:{codeSplitting:{groups:[{name:'react',test:/[\\/]node_modules[\\/](react|react-dom|scheduler)[\\/]/}]}}},
 },
});
