import { useEffect, useState } from 'react';
import type { AssistantClient, Workflow } from '../api/types';
import { isWorkspace } from './useAssistant';

/**
 * The guided workflows the backend offers. Empty until they arrive, when it
 * offers none, and when they could not be read: the page then simply shows
 * no activities, which is what a server with them switched off looks like.
 */
export function useWorkflows(client: AssistantClient): Workflow[] {
  const [workflows, setWorkflows] = useState<Workflow[]>([]);

  useEffect(() => {
    if (!isWorkspace(client)) return;
    const controller = new AbortController();
    client
      .listWorkflows(controller.signal)
      .then((list) => {
        if (!controller.signal.aborted) setWorkflows(list);
      })
      .catch(() => undefined);
    return () => controller.abort();
  }, [client]);

  return workflows;
}
