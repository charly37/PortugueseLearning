import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  Alert,
  Box,
  Button,
  Chip,
  CircularProgress,
  Container,
  Paper,
  Typography,
} from '@mui/material';
import ArrowBackIcon from '@mui/icons-material/ArrowBack';
import CalendarTodayIcon from '@mui/icons-material/CalendarToday';
import MenuBookIcon from '@mui/icons-material/MenuBook';
import LightbulbIcon from '@mui/icons-material/Lightbulb';

interface GrammarExample {
  pt: string;
  native: string;
  note?: string;
}

interface GrammarSection {
  heading_pt: string;
  heading_native: string;
  body_native: string;
  examples: GrammarExample[];
}

interface GrammarLesson {
  id: string;
  weekStart: string;
  weekEnd: string;
  language: string;
  level: string;
  topic: {
    slug: string | null;
    title_pt: string | null;
    title_native: string | null;
  };
  summary: string;
  sections: GrammarSection[];
  keyPoints: string[];
  status: string;
}

interface GrammarLessonPageProps {
  onBackHome: () => void;
}

const ACCENT = '#0d9488';

const GrammarLessonPage: React.FC<GrammarLessonPageProps> = ({ onBackHome }) => {
  const { t, i18n } = useTranslation();
  const language = i18n.language?.startsWith('fr') ? 'fr' : 'en';
  const [lesson, setLesson] = useState<GrammarLesson | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<'notFound' | 'error' | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    setLesson(null);

    fetch(`/api/grammar-lessons/current?language=${language}`)
      .then(res => {
        if (res.status === 404) {
          if (!cancelled) setError('notFound');
          return null;
        }
        if (!res.ok) {
          if (!cancelled) setError('error');
          return null;
        }
        return res.json();
      })
      .then(json => {
        if (!cancelled && json?.lesson) setLesson(json.lesson as GrammarLesson);
      })
      .catch(() => {
        if (!cancelled) setError('error');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [language]);

  const formatDate = (iso: string) =>
    new Date(iso).toLocaleDateString(language === 'fr' ? 'fr-FR' : 'en-GB', {
      day: 'numeric',
      month: 'long',
    });

  return (
    <Box sx={{ pt: 10, pb: 6, bgcolor: 'background.default', minHeight: '100vh' }}>
      <Container maxWidth="md">
        <Button startIcon={<ArrowBackIcon />} onClick={onBackHome} sx={{ mb: 3 }}>
          {t('common.back')}
        </Button>

        {loading && (
          <Box sx={{ display: 'flex', justifyContent: 'center', mt: 8 }}>
            <CircularProgress />
          </Box>
        )}

        {!loading && error === 'notFound' && (
          <Alert severity="info">{t('grammarLesson.notFound')}</Alert>
        )}

        {!loading && error === 'error' && (
          <Alert severity="error">{t('grammarLesson.error')}</Alert>
        )}

        {!loading && !error && lesson && (
          <>
            {/* Header */}
            <Paper
              elevation={2}
              sx={{
                p: 4,
                mb: 3,
                borderLeft: `4px solid ${ACCENT}`,
                display: 'flex',
                alignItems: 'flex-start',
                gap: 3,
              }}
            >
              <MenuBookIcon sx={{ fontSize: 48, color: ACCENT, flexShrink: 0, mt: 0.5 }} />
              <Box sx={{ flexGrow: 1 }}>
                <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 1, mb: 1.5 }}>
                  <Chip label={lesson.level} color="primary" size="small" />
                  <Chip
                    icon={<CalendarTodayIcon sx={{ fontSize: '0.8rem !important' }} />}
                    label={`${formatDate(lesson.weekStart)} – ${formatDate(lesson.weekEnd)}`}
                    size="small"
                    variant="outlined"
                  />
                </Box>
                <Typography variant="h4" sx={{ fontWeight: 700, mb: 0.5 }}>
                  {lesson.topic.title_pt}
                </Typography>
                <Typography variant="subtitle1" color="text.secondary" sx={{ fontStyle: 'italic' }}>
                  {lesson.topic.title_native}
                </Typography>
                {lesson.summary && (
                  <Typography variant="body1" sx={{ mt: 2 }}>
                    {lesson.summary}
                  </Typography>
                )}
              </Box>
            </Paper>

            {/* Sections */}
            {lesson.sections.map((section, index) => (
              <Paper
                key={`${section.heading_pt}-${index}`}
                elevation={1}
                sx={{
                  p: 3,
                  mb: 2,
                  '&:hover': { boxShadow: 3 },
                  transition: 'box-shadow 0.2s',
                }}
              >
                <Box sx={{ display: 'flex', alignItems: 'flex-start', gap: 2 }}>
                  <Box
                    sx={{
                      width: 28,
                      height: 28,
                      borderRadius: '50%',
                      bgcolor: ACCENT,
                      color: 'white',
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      flexShrink: 0,
                      fontSize: '0.75rem',
                      fontWeight: 700,
                      mt: 0.25,
                    }}
                  >
                    {index + 1}
                  </Box>

                  <Box sx={{ flexGrow: 1, minWidth: 0 }}>
                    <Typography variant="h6" sx={{ fontWeight: 600 }}>
                      {section.heading_pt}
                    </Typography>
                    <Typography
                      variant="body2"
                      color="text.secondary"
                      sx={{ fontStyle: 'italic', mb: 1.5 }}
                    >
                      {section.heading_native}
                    </Typography>
                    <Typography variant="body1" sx={{ lineHeight: 1.6 }}>
                      {section.body_native}
                    </Typography>

                    {section.examples.length > 0 && (
                      <Box
                        sx={{
                          mt: 2,
                          p: 2,
                          borderRadius: 2,
                          bgcolor: 'action.hover',
                        }}
                      >
                        {section.examples.map((example, exampleIndex) => (
                          <Box
                            key={exampleIndex}
                            sx={{ mb: exampleIndex < section.examples.length - 1 ? 1.5 : 0 }}
                          >
                            <Typography variant="body1" sx={{ fontWeight: 600 }}>
                              {example.pt}
                            </Typography>
                            <Typography
                              variant="body2"
                              color="text.secondary"
                              sx={{ fontStyle: 'italic' }}
                            >
                              {example.native}
                            </Typography>
                            {example.note && (
                              <Typography
                                variant="caption"
                                color="text.secondary"
                                sx={{ display: 'block', mt: 0.5 }}
                              >
                                {example.note}
                              </Typography>
                            )}
                          </Box>
                        ))}
                      </Box>
                    )}
                  </Box>
                </Box>
              </Paper>
            ))}

            {/* Key points */}
            {lesson.keyPoints.length > 0 && (
              <Paper
                elevation={2}
                sx={{
                  p: 3,
                  mt: 3,
                  borderLeft: `4px solid ${ACCENT}`,
                }}
              >
                <Box sx={{ display: 'flex', alignItems: 'center', gap: 1.5, mb: 2 }}>
                  <LightbulbIcon sx={{ color: ACCENT }} />
                  <Typography variant="h6" sx={{ fontWeight: 600 }}>
                    {t('grammarLesson.keyPoints')}
                  </Typography>
                </Box>
                <Box component="ul" sx={{ m: 0, pl: 3 }}>
                  {lesson.keyPoints.map((point, index) => (
                    <Typography
                      component="li"
                      key={index}
                      variant="body1"
                      sx={{ mb: index < lesson.keyPoints.length - 1 ? 1 : 0 }}
                    >
                      {point}
                    </Typography>
                  ))}
                </Box>
              </Paper>
            )}
          </>
        )}
      </Container>
    </Box>
  );
};

export default GrammarLessonPage;
