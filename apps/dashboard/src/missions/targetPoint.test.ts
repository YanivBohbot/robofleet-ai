import { describe, expect, it } from 'vitest';

import {
  EMPTY_DRAFT,
  draftOf,
  formatTarget,
  hasEmptyField,
  namedTarget,
  readDraft,
  snapToNamedPoint,
} from './targetPoint';

describe('target point', () => {
  it('reads the two fields, rounded to 0.1 m: what is shown is what is sent', () => {
    expect(readDraft({ x: '30', y: '20.0' })).toEqual({ x_m: 30, y_m: 20 });
    expect(readDraft({ x: '12.34', y: ' 5.06 ' })).toEqual({ x_m: 12.3, y_m: 5.1 });
    expect(readDraft(draftOf({ x_m: 12.3, y_m: 5.1 }))).toEqual({ x_m: 12.3, y_m: 5.1 });
  });

  it('accepts the walls and refuses anything outside the floor', () => {
    expect(readDraft({ x: '0', y: '25' })).toEqual({ x_m: 0, y_m: 25 });
    expect(readDraft({ x: '40.1', y: '3' })).toBeNull();
    expect(readDraft({ x: '3', y: '-1' })).toBeNull();
  });

  it('has no target while a field is empty or not a number', () => {
    expect(readDraft(EMPTY_DRAFT)).toBeNull();
    expect(readDraft({ x: '3', y: '' })).toBeNull();
    expect(readDraft({ x: 'abc', y: '2' })).toBeNull();
  });

  it('only complains once both fields are filled', () => {
    expect(hasEmptyField(EMPTY_DRAFT)).toBe(true);
    expect(hasEmptyField({ x: '3', y: '' })).toBe(true);
    expect(hasEmptyField({ x: '99', y: '2' })).toBe(false);
  });

  it('names the points A to E in the text', () => {
    expect(formatTarget({ x_m: 30, y_m: 20 })).toBe('C (30.0, 20.0)');
    expect(formatTarget({ x_m: 12.3, y_m: 4 })).toBe('(12.3, 4.0)');
    expect(namedTarget('E')).toEqual({ x_m: 20, y_m: 12.5 });
  });

  it('takes a click close to a named point as that point', () => {
    expect(snapToNamedPoint({ x_m: 30.5, y_m: 19.6 })).toEqual({ x_m: 30, y_m: 20 });
    expect(snapToNamedPoint({ x_m: 31.5, y_m: 20 })).toEqual({ x_m: 31.5, y_m: 20 });
  });
});
