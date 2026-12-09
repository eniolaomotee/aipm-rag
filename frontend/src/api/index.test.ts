import { describe, expect, it } from 'vitest';
import { createClient } from './index';

describe('createClient', () => {
  it('uses the mock unless the real backend is asked for by name', () => {
    expect(createClient({} as ImportMetaEnv).kind).toBe('mock');
    expect(createClient({ VITE_API_MODE: 'mock' } as ImportMetaEnv).kind).toBe('mock');
    expect(createClient({ VITE_API_MODE: 'http' } as ImportMetaEnv).kind).toBe('http');
  });
});
