import type { AssistantAnswer, LibraryDocument } from '../types';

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

/** The model's own answer when the documents do not cover a project-management question. Unchecked. */
export const generalAnswer: AssistantAnswer = {
  basis: 'general_knowledge',
  answer:
    'A stand-up is a short daily meeting, usually fifteen minutes, where each person says what they finished, ' +
    'what they will do next and what is in their way.\n\nIt is for keeping the team in step, not for solving problems on the spot.',
  sources: [],
  insufficient_context: true,
  evidence_level: 'none',
  limitation: 'This is general guidance. It does not come from your course documents, so check it against them.',
  retrieved_chunk_ids: [9020, 9021],
  rejected_citations: [],
};

/** What the mock answers to a follow-up, so a second turn reads differently from the first. */
export const followUpAnswer: AssistantAnswer = {
  answer:
    'Put more simply: the charter is the one-page agreement that says what the project is for, who is in charge ' +
    'of it, and what it is expected to deliver.',
  sources: [sufficientAnswer.sources[0]],
  insufficient_context: false,
  evidence_level: 'sufficient',
  limitation: null,
  retrieved_chunk_ids: [9001, 9006, 9002, 9007, 9008],
  rejected_citations: [],
};

/** Invented library entries. The first three are the documents the mock answers cite. */
export const libraryDocuments: LibraryDocument[] = [
  {
    document_id: 'mock-charter-guide',
    title: 'Sample Charter Guide (mock data)',
    file_type: 'pdf',
    source_type: 'general',
    collection: 'general',
    attribution: '© Example Institute, 2024 (invented for the mock)',
    usage_conditions: 'Free to share for teaching with attribution (invented for the mock).',
    version_number: 2,
  },
  {
    document_id: 'mock-charter-template',
    title: 'Sample Charter Template (mock data)',
    file_type: 'docx',
    source_type: 'template',
    collection: 'school',
    attribution: null,
    usage_conditions: null,
    version_number: 1,
  },
  {
    document_id: 'mock-risk-workbook',
    title: 'Sample Risk Register Workbook (mock data)',
    file_type: 'xlsx',
    source_type: 'template',
    collection: 'general',
    attribution: 'Example PM Office (invented for the mock)',
    usage_conditions: 'Internal teaching use only (invented for the mock).',
    version_number: 1,
  },
  {
    document_id: 'mock-course-handbook',
    title: 'Sample Course Handbook (mock data)',
    file_type: 'pdf',
    source_type: 'school',
    collection: 'school',
    attribution: 'Example School (invented for the mock)',
    usage_conditions: null,
    version_number: 3,
  },
];
