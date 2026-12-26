// The note editor's CodeMirror extensions, shared by the web app
// (server/assets/editor) and the native app (native/ui). The hosts own the
// view, the theme and the saving; this is what makes Markdown read as it is
// typed.

export {
  continueList,
  indentList,
  outdentList,
  toggleBold,
  toggleCode,
  toggleItalic,
} from './keys';
export {
  hostedEditor,
  isImageName,
  linkTarget,
  noteHost,
  wikiParts,
  type LinkKind,
  type NoteHost,
  type OpenLink,
} from './host';
export { closeFind, findReplace, openFind, type FindOptions } from './find';
export { TOOLS, toolbar, type ToolbarOptions } from './toolbar';
export { insertFiles, pendingUploads, type Pending } from './uploads';
export {
  cycleHeading,
  insertLink,
  insertUrlLink,
  toggleBullet,
  toggleTask,
} from './keys';
export { frontmatterEnd, journalMarkdown } from './markdown';
export {
  buildDecorations,
  livePreview,
  previewField,
  remoteImages,
  type LivePreviewOptions,
} from './preview';
