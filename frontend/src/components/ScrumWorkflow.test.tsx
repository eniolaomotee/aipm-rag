
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ScrumWorkflow } from './ScrumWorkflow';

describe('ScrumWorkflow', () => {
  it('displays all five Scrum workflows', () => {
    render(<ScrumWorkflow onSend={vi.fn()} />);

    expect(screen.getByText('Sprint Planning')).toBeInTheDocument();
    expect(screen.getByText('Daily Stand-up')).toBeInTheDocument();
    expect(screen.getByText('Sprint Review')).toBeInTheDocument();
    expect(screen.getByText('Sprint Retrospective')).toBeInTheDocument();
    expect(screen.getByText('User Stories')).toBeInTheDocument();
  });

  it('starts the selected Sprint Planning workflow', () => {
    const onSend = vi.fn();
    render(<ScrumWorkflow onSend={onSend} />);

    fireEvent.click(screen.getByText('Sprint Planning'));
    fireEvent.click(screen.getByRole('button', {
      name: 'Start Scrum workflow',
    }));

    expect(onSend).toHaveBeenCalledWith(
      expect.stringContaining('Help me conduct sprint planning'),
    );
  });

  it('does not start a workflow without selecting one', () => {
    const onSend = vi.fn();
    render(<ScrumWorkflow onSend={onSend} />);

    fireEvent.click(screen.getByRole('button', {
      name: 'Start Scrum workflow',
    }));

    expect(onSend).not.toHaveBeenCalled();
  });

  it('disables workflow selection and starting while busy', () => {
    const onSend = vi.fn();
    render(<ScrumWorkflow onSend={onSend} disabled />);

    expect(screen.getByText('Sprint Planning').closest('button'))
      .toBeDisabled();

    expect(screen.getByRole('button', {
      name: 'Start Scrum workflow',
    })).toBeDisabled();
  });

  it('starts the User Stories workflow when selected', () => {
    const onSend = vi.fn();
    render(<ScrumWorkflow onSend={onSend} />);

    fireEvent.click(screen.getByText('User Stories'));
    fireEvent.click(screen.getByRole('button', {
      name: 'Start Scrum workflow',
    }));

    expect(onSend).toHaveBeenCalledWith(
      expect.stringContaining('user story with acceptance criteria'),
    );
  });
});
