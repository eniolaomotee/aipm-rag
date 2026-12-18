import { describe, expect, it } from 'vitest';
import { whenGroup } from './format';

/** A local time, so the test reads the same in any time zone. */
const at = (y: number, m: number, d: number, h = 12) => new Date(y, m - 1, d, h).toISOString();
const now = new Date(2026, 11, 18, 9);

describe('the heading a stored time is listed under', () => {
  it('is Today from local midnight on', () => {
    expect(whenGroup(at(2026, 12, 18, 0), now)).toBe('Today');
    expect(whenGroup(at(2026, 12, 18, 8), now)).toBe('Today');
  });

  it('is Yesterday for the day before, however late', () => {
    expect(whenGroup(at(2026, 12, 17, 23), now)).toBe('Yesterday');
  });

  it('is Earlier this week for the five days before that', () => {
    expect(whenGroup(at(2026, 12, 16), now)).toBe('Earlier this week');
    expect(whenGroup(at(2026, 12, 12), now)).toBe('Earlier this week');
  });

  it('is the month after that', () => {
    expect(whenGroup(at(2026, 12, 11), now)).toBe('December 2026');
    expect(whenGroup(at(2026, 11, 30), now)).toBe('November 2026');
  });

  it('is Earlier when the time cannot be read', () => {
    expect(whenGroup('not a time', now)).toBe('Earlier');
  });
});
