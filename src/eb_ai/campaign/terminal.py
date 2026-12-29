"""Native terminal-screen evidence, kept separate from round completion."""


class CampaignTerminal(RuntimeError):
    def __init__(self,observation):
        self.observation=dict(observation)
        super().__init__('Native campaign terminal screen observed')


def terminal_observation(reply):
    value=reply.get('campaign_terminal')
    if value is None:return None
    if not isinstance(value,dict) or value.get('phase')!='observed':
        raise RuntimeError('Unqualified native campaign terminal screen: '+str(value))
    for key in ('root_identity','result_identity'):
        if type(value.get(key))is not int or value[key]<=0:raise RuntimeError('Native terminal identity is missing')
    for key in ('viewer_faction','original_human'):
        if type(value.get(key))is not int or not 0<=value[key]<21:raise RuntimeError('Native terminal faction binding differs')
    if type(value.get('winner_faction'))is not int or not -1<=value['winner_faction']<21 or type(value.get('screen_victory'))is not bool:
        raise RuntimeError('Native terminal result is unqualified')
    if type(value.get('turn'))is not int or value['turn']<0:raise RuntimeError('Native terminal turn is missing')
    return dict(value)


def raise_if_terminal(reply):
    value=terminal_observation(reply)
    if value is not None:raise CampaignTerminal(value)


def human_outcome(value,human):
    if value['original_human']!=human:raise RuntimeError('Terminal screen belongs to a different original human')
    if value.get('cause')=='declared-faction-victory':
        if not 0<=value['winner_faction']<21:raise RuntimeError('Native declared campaign winner is missing')
        return 'victory' if value['winner_faction']==human else 'defeat'
    if value['viewer_faction']!=human:return 'unclassified-temporary-faction-screen'
    return 'victory' if value['screen_victory'] else 'defeat'
