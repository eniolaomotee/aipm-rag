import type { AssistantAnswer } from '../types';

/**
 * Invented answers for the mock adapter. The documents, wording and IDs are
 * made up; nothing here is quoted from the real corpus.
 */

export const sufficientAnswer: AssistantAnswer = {
  answer:
    'A project charter names the project and its purpose, states the objectives and how success will be judged, ' +
    'and identifies the sponsor and the project manager together with the authority the manager is given.\n\n' +
    'It also records the main deliverables, a summary schedule and budget, the key stakeholders, and the ' +
    'assumptions, constraints and high-level risks known at the start.',
  sources: [
    {
      chunk_id: 9001,
      document_id: 'mock-charter-guide',
      document_title: 'Sample Charter Guide (mock data)',
      page: 4,
      chunk_index: 1,
      version_number: 2,
      source_type: 'general',
      collection: 'general',
      attribution: '© Example Institute, 2024 (invented for the mock)',
      usage_conditions: 'Free to share for teaching with attribution (invented for the mock).',
    },
    {
      chunk_id: 9002,
      document_id: 'mock-charter-template',
      document_title: 'Sample Charter Template (mock data)',
      page: null,
      chunk_index: 0,
      version_number: 1,
      source_type: 'template',
      collection: 'school',
      attribution: null,
      usage_conditions: null,
    },
  ],
  insufficient_context: false,
  evidence_level: 'sufficient',
  limitation: null,
  retrieved_chunk_ids: [9001, 9002, 9003, 9004, 9005],
  rejected_citations: [],
};

export const partialAnswer: AssistantAnswer = {
  answer:
    'The documents describe a risk register as a table with one row per risk: a description, its cause, ' +
    'the probability and impact, an owner, and the planned response.',
  sources: [
    {
      chunk_id: 9010,
      document_id: 'mock-risk-workbook',
      document_title: 'Sample Risk Register Workbook (mock data)',
      page: 2,
      chunk_index: 0,
      version_number: 1,
      source_type: 'template',
      collection: 'general',
      attribution: 'Example PM Office (invented for the mock)',
      usage_conditions: 'Internal teaching use only (invented for the mock).',
    },
  ],
  insufficient_context: false,
  evidence_level: 'partial',
  limitation: 'The documents do not say how often the register should be reviewed.',
  retrieved_chunk_ids: [9010, 9011, 9012, 9013, 9014],
  rejected_citations: ['77'],
};

export const declinedAnswer: AssistantAnswer = {
  answer:
    'The available project-management documents do not contain enough information to answer this question reliably.',
  sources: [],
  insufficient_context: true,
  evidence_level: 'none',
  limitation: 'The retrieved passages are about project planning and do not mention this topic.',
  retrieved_chunk_ids: [9020, 9021, 9022, 9023, 9024],
  rejected_citations: [],
};
