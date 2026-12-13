import { useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useId, useRef, useState, type SubmitEvent } from 'react';

import { ApiError, NetworkError } from '../api/http';
import {
  CAPABILITIES,
  REGISTER_FIELDS,
  deriveRobotId,
  parseRobot,
  parseRobotPage,
  registerFieldOf,
  validateRegistration,
  type Capability,
  type FieldErrors,
  type RegisterField,
  type RegisterFormValues,
  type RegisterRobotRequest,
  type Robot,
} from '../api/robots';
import { ContractError } from '../api/types';
import { useAuthedRequest, useAuthedRequestWithStatus } from '../auth/AuthContext';
import { robotRequestError } from './DiagnosticsView';

/** Query key prefix of every registry read; a registration invalidates all of them. */
export const REGISTRY_KEY = ['registry'] as const;
const PAGE_SIZE = 50;

function useRobotPages() {
  const request = useAuthedRequest();
  return useInfiniteQuery({
    queryKey: [...REGISTRY_KEY, 'robots'],
    queryFn: async ({ pageParam, signal }) => {
      const query = new URLSearchParams({ limit: String(PAGE_SIZE) });
      if (pageParam !== null) {
        query.set('cursor', pageParam);
      }
      return parseRobotPage(await request(`/api/v1/robots?${query.toString()}`, { signal }));
    },
    initialPageParam: null as string | null,
    // An empty cursor would loop on "Load more": treat it as the last page.
    getNextPageParam: (lastPage) =>
      lastPage.next_cursor === null || lastPage.next_cursor === '' ? null : lastPage.next_cursor,
    retry: false,
  });
}

function RobotList() {
  const pages = useRobotPages();
  const robots = pages.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <section className="panel" aria-labelledby="registry-title">
      <div className="panel__head">
        <h2 id="registry-title" className="panel__title">
          Registered robots{' '}
          <span className="panel__count">{pages.data === undefined ? '' : robots.length}</span>
        </h2>
        <p className="table-note">GET /api/v1/robots, by robot id, {PAGE_SIZE} per page.</p>
      </div>
      {pages.isPending && <p className="empty">Loading the registry…</p>}
      {pages.isError && (
        <p className="form-error" role="alert">
          {robotRequestError(pages.error, 'registry')}
        </p>
      )}
      {pages.data !== undefined && robots.length === 0 && (
        <p className="empty">No robot is registered yet.</p>
      )}
      {robots.length > 0 && (
        <div className="table-wrap">
          <table className="fleet-table registry-table" aria-label="Registered robots">
            <thead>
              <tr>
                <th scope="col">Robot</th>
                <th scope="col">Serial number</th>
                <th scope="col">Model</th>
                <th scope="col">Site</th>
                <th scope="col">Capabilities</th>
                <th scope="col">Firmware</th>
                <th scope="col">Software</th>
                <th scope="col">Lifecycle</th>
                <th scope="col">Registered (UTC)</th>
              </tr>
            </thead>
            <tbody>
              {robots.map((robot) => (
                <tr key={robot.robot_id} data-robot-id={robot.robot_id}>
                  <th scope="row" className="cell-strong">
                    {robot.robot_id}
                  </th>
                  <td>{robot.serial_number}</td>
                  <td>{robot.model}</td>
                  <td>{robot.site_id}</td>
                  <td className="cell-wrap">
                    {robot.capabilities.length === 0 ? '—' : robot.capabilities.join(', ')}
                  </td>
                  <td>{robot.firmware_version ?? '—'}</td>
                  <td>{robot.software_version ?? '—'}</td>
                  <td>{robot.lifecycle_state}</td>
                  <td className="num">{formatRegisteredAt(robot.registered_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {pages.hasNextPage && (
        <div className="panel__foot">
          <button
            type="button"
            className="button"
            disabled={pages.isFetchingNextPage}
            onClick={() => {
              void pages.fetchNextPage();
            }}
          >
            {pages.isFetchingNextPage ? 'Loading…' : 'Load more'}
          </button>
        </div>
      )}
    </section>
  );
}

/** "2026-12-09 10:41" (UTC) from an RFC 3339 string; the raw value if it does not parse. */
function formatRegisteredAt(value: string): string {
  const ms = Date.parse(value);
  if (Number.isNaN(ms)) {
    return value;
  }
  return new Date(ms).toISOString().slice(0, 16).replace('T', ' ');
}

// --- Registration form ---------------------------------------------------------------------------

type Outcome =
  | { kind: 'created' | 'unchanged'; robot: Robot }
  | { kind: 'conflict'; robotId: string; fields: { field: string; message: string }[] }
  | { kind: 'invalid'; messages: string[] }
  | { kind: 'forbidden' | 'error'; message: string };

const EMPTY: RegisterFormValues = {
  serial_number: '',
  model: '',
  site_id: '',
  capabilities: [],
  firmware_version: '',
  software_version: '',
};

const LABELS: Record<RegisterField, string> = {
  serial_number: 'Serial number',
  model: 'Model',
  site_id: 'Site id',
  capabilities: 'Capabilities',
  firmware_version: 'Firmware version',
  software_version: 'Software version',
};

const HINTS: Partial<Record<RegisterField, string>> = {
  serial_number: 'Letters, digits and -, up to 40.',
  model: 'Like sim-amr-v1. Letters, digits, . _ : -, up to 64.',
  site_id: 'Like warehouse-1. Letters, digits, . _ : -, up to 64.',
  firmware_version: 'Like 1.2.0. Leave empty if unknown.',
  software_version: 'Leave empty if unknown.',
};

type TextField = Exclude<RegisterField, 'capabilities'>;
const TEXT_FIELDS: readonly TextField[] = [
  'serial_number',
  'model',
  'site_id',
  'firmware_version',
  'software_version',
];

/** Maps a failed POST to an outcome, plus the field errors a 400 points at. */
function failureOutcome(
  error: unknown,
  robotId: string,
): { outcome: Outcome; fieldErrors: FieldErrors } {
  if (error instanceof ApiError) {
    const errors = error.problem?.errors ?? [];
    if (error.status === 409) {
      return {
        outcome: {
          kind: 'conflict',
          robotId,
          fields: errors.map((entry) => ({
            field: entry.field ?? '',
            message: entry.message,
          })),
        },
        fieldErrors: {},
      };
    }
    if (error.status === 400) {
      const fieldErrors: FieldErrors = {};
      const messages: string[] = [];
      for (const entry of errors) {
        const field = registerFieldOf(entry.field);
        if (field === null) {
          messages.push(entry.message);
        } else {
          fieldErrors[field] ??= `The server says: ${entry.message}`;
        }
      }
      if (errors.length === 0) {
        messages.push(error.problem?.detail ?? 'The server rejected the request.');
      }
      return { outcome: { kind: 'invalid', messages }, fieldErrors };
    }
    if (error.status === 403) {
      return {
        outcome: {
          kind: 'forbidden',
          message: 'Your role cannot register robots (403). Only an admin can.',
        },
        fieldErrors: {},
      };
    }
  }
  if (error instanceof ContractError) {
    return {
      outcome: { kind: 'error', message: 'The answer does not match the API contract.' },
      fieldErrors: {},
    };
  }
  if (error instanceof NetworkError) {
    return {
      outcome: { kind: 'error', message: 'The backend cannot be reached. Try again.' },
      fieldErrors: {},
    };
  }
  const status = error instanceof ApiError ? ` (HTTP ${String(error.status)})` : '';
  return {
    outcome: { kind: 'error', message: `The registration failed${status}. Try again.` },
    fieldErrors: {},
  };
}

function OutcomeMessage({ outcome }: { outcome: Outcome }) {
  switch (outcome.kind) {
    case 'created':
      return (
        <>
          <strong>Registered.</strong> {outcome.robot.robot_id} is in the registry. It has no live
          state until it sends telemetry.
        </>
      );
    case 'unchanged':
      return (
        <>
          <strong>Already registered with the same data.</strong> {outcome.robot.robot_id} was not
          changed.
        </>
      );
    case 'conflict':
      return (
        <>
          <strong>Conflict.</strong> {outcome.robotId} is registered with different data. Nothing
          was changed.
          {outcome.fields.length > 0 && (
            <ul className="outcome__list">
              {outcome.fields.map((entry, index) => (
                <li key={index}>
                  {entry.field}: {entry.message}
                </li>
              ))}
            </ul>
          )}
        </>
      );
    case 'invalid':
      return (
        <>
          <strong>The server rejected the request.</strong> Fix the marked fields.
          {outcome.messages.length > 0 && (
            <ul className="outcome__list">
              {outcome.messages.map((message, index) => (
                <li key={index}>{message}</li>
              ))}
            </ul>
          )}
        </>
      );
    case 'forbidden':
    case 'error':
      return <>{outcome.message}</>;
  }
}

/**
 * POST /api/v1/robots. Shown to ADMIN only (src/app/views.ts), but that is a convenience: the
 * backend's RBAC (`@Roles('ADMIN')`) and DTO validation are the real enforcement, and the 403 and
 * 400 answers are handled here as well.
 */
export function RegisterForm() {
  const request = useAuthedRequestWithStatus();
  const queryClient = useQueryClient();
  const baseId = useId();
  const [values, setValues] = useState<RegisterFormValues>(EMPTY);
  const [errors, setErrors] = useState<FieldErrors>({});
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const outcomeRef = useRef<HTMLDivElement>(null);
  const inputs = useRef(new Map<RegisterField, HTMLInputElement>());

  const mutation = useMutation({
    mutationFn: async (body: RegisterRobotRequest) => {
      const response = await request('/api/v1/robots', { method: 'POST', body });
      return { status: response.status, robot: parseRobot(response.body) };
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: REGISTRY_KEY }),
  });

  const id = (field: RegisterField, part: 'input' | 'hint' | 'error') =>
    `${baseId}-${field}-${part}`;

  function focusField(field: RegisterField) {
    inputs.current.get(field)?.focus();
  }

  function focusOutcome() {
    // After React commits the message.
    requestAnimationFrame(() => {
      outcomeRef.current?.focus();
    });
  }

  function firstInvalid(fieldErrors: FieldErrors): RegisterField | undefined {
    return REGISTER_FIELDS.find((field) => fieldErrors[field] !== undefined);
  }

  async function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    if (mutation.isPending) {
      return;
    }
    const checked = validateRegistration(values);
    if (!checked.ok) {
      setErrors(checked.errors);
      setOutcome(null);
      const field = firstInvalid(checked.errors);
      if (field !== undefined) {
        focusField(field);
      }
      return;
    }
    setErrors({});
    const robotId = deriveRobotId(checked.body.serial_number);
    try {
      const { status, robot } = await mutation.mutateAsync(checked.body);
      setOutcome({ kind: status === 201 ? 'created' : 'unchanged', robot });
      if (status === 201) {
        setValues(EMPTY);
      }
      focusOutcome();
    } catch (error) {
      const failure = failureOutcome(error, robotId);
      setErrors(failure.fieldErrors);
      setOutcome(failure.outcome);
      const field = firstInvalid(failure.fieldErrors);
      if (field === undefined) {
        focusOutcome();
      } else {
        focusField(field);
      }
    }
  }

  function setText(field: TextField, value: string) {
    setValues((current) => ({ ...current, [field]: value }));
  }

  function toggleCapability(capability: Capability, on: boolean) {
    setValues((current) => ({
      ...current,
      capabilities: on
        ? [...current.capabilities, capability]
        : current.capabilities.filter((c) => c !== capability),
    }));
  }

  const describedBy = (field: RegisterField) =>
    [
      HINTS[field] === undefined ? null : id(field, 'hint'),
      errors[field] === undefined ? null : id(field, 'error'),
    ]
      .filter((value): value is string => value !== null)
      .join(' ') || undefined;

  const outcomeTone =
    outcome === null
      ? ''
      : outcome.kind === 'created' || outcome.kind === 'unchanged'
        ? 'outcome--ok'
        : 'outcome--error';

  return (
    <section className="panel panel--mint" aria-labelledby={`${baseId}-title`}>
      <h2 id={`${baseId}-title`} className="panel__title">
        Register a robot
      </h2>
      <p className="panel__lead">
        Admins only. Registering the same serial with the same data again changes nothing.
      </p>
      <form className="register" noValidate onSubmit={(event) => void onSubmit(event)}>
        {TEXT_FIELDS.slice(0, 3).map((field) => (
          <TextInput
            key={field}
            field={field}
            value={values[field]}
            error={errors[field]}
            ids={{ input: id(field, 'input'), hint: id(field, 'hint'), error: id(field, 'error') }}
            describedBy={describedBy(field)}
            onChange={setText}
            register={(node) => {
              registerNode(inputs.current, field, node);
            }}
          />
        ))}
        {values.serial_number !== '' && errors.serial_number === undefined && (
          <p className="register__derived">
            Robot id: <span className="cell-strong">{deriveRobotId(values.serial_number)}</span>. A
            serial that differs only by case maps to the same id and is a conflict.
          </p>
        )}
        <fieldset
          className="register__caps"
          aria-describedby={
            errors.capabilities === undefined ? undefined : id('capabilities', 'error')
          }
        >
          <legend className="field__label">Capabilities</legend>
          <div className="register__checks">
            {CAPABILITIES.map((capability, index) => (
              <label key={capability} className="check">
                <input
                  type="checkbox"
                  checked={values.capabilities.includes(capability)}
                  aria-invalid={errors.capabilities === undefined ? undefined : true}
                  ref={
                    index === 0
                      ? (node) => {
                          registerNode(inputs.current, 'capabilities', node);
                        }
                      : undefined
                  }
                  onChange={(event) => {
                    toggleCapability(capability, event.target.checked);
                  }}
                />
                {capability}
              </label>
            ))}
          </div>
          {errors.capabilities !== undefined && (
            <p id={id('capabilities', 'error')} className="field__error">
              {errors.capabilities}
            </p>
          )}
        </fieldset>
        {TEXT_FIELDS.slice(3).map((field) => (
          <TextInput
            key={field}
            field={field}
            value={values[field]}
            error={errors[field]}
            ids={{ input: id(field, 'input'), hint: id(field, 'hint'), error: id(field, 'error') }}
            describedBy={describedBy(field)}
            onChange={setText}
            register={(node) => {
              registerNode(inputs.current, field, node);
            }}
          />
        ))}
        <div className="register__actions">
          <button className="button button--primary" type="submit" disabled={mutation.isPending}>
            {mutation.isPending ? 'Registering…' : 'Register robot'}
          </button>
        </div>
      </form>
      <div
        ref={outcomeRef}
        className={`outcome ${outcomeTone}`}
        role="group"
        aria-label="Registration result"
        tabIndex={-1}
        hidden={outcome === null}
      >
        {outcome !== null && <OutcomeMessage outcome={outcome} />}
      </div>
    </section>
  );
}

function registerNode(
  map: Map<RegisterField, HTMLInputElement>,
  field: RegisterField,
  node: HTMLInputElement | null,
) {
  if (node === null) {
    map.delete(field);
  } else {
    map.set(field, node);
  }
}

interface TextInputProps {
  field: TextField;
  value: string;
  error: string | undefined;
  ids: { input: string; hint: string; error: string };
  describedBy: string | undefined;
  onChange: (field: TextField, value: string) => void;
  register: (node: HTMLInputElement | null) => void;
}

function TextInput({ field, value, error, ids, describedBy, onChange, register }: TextInputProps) {
  const hint = HINTS[field];
  const optional = field === 'firmware_version' || field === 'software_version';
  return (
    <div className="field">
      <label className="field__label" htmlFor={ids.input}>
        {LABELS[field]}
        {optional && <span className="field__optional"> (optional)</span>}
      </label>
      <input
        ref={register}
        id={ids.input}
        className="field__input"
        type="text"
        autoComplete="off"
        spellCheck={false}
        required={!optional}
        value={value}
        aria-invalid={error === undefined ? undefined : true}
        aria-describedby={describedBy}
        onChange={(event) => {
          onChange(field, event.target.value);
        }}
      />
      {hint !== undefined && (
        <p id={ids.hint} className="field__hint">
          {hint}
        </p>
      )}
      {error !== undefined && (
        <p id={ids.error} className="field__error">
          {error}
        </p>
      )}
    </div>
  );
}

/** Admin view: the robot registry with paging, and the registration form. */
export function RegistryView() {
  return (
    <main className="page page--split page--registry">
      <div className="page__main">
        <RobotList />
      </div>
      <aside className="page__side" aria-label="Register a robot">
        <RegisterForm />
      </aside>
    </main>
  );
}
