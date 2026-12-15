/** A <dialog> shown as a modal while it's in the page (`use:modal`): the
 * sheets in +page.svelte and the components. */
export function modal(node: HTMLDialogElement) {
  node.showModal();
  return {
    destroy() {
      node.close();
    },
  };
}
